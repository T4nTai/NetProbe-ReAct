"""Optional shared login for the HTTPS proxy. Sessions live in one dashboard process."""

import asyncio
import hashlib
import secrets
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

COOKIE = "__Host-netprobe"
TTL = 8 * 3600
LOGIN = """<!doctype html>
<html lang="vi"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Đăng nhập · NetProbe</title>
<style>
*{box-sizing:border-box}
body{margin:0;display:grid;place-items:center;min-height:100svh;background:#0a121c;
color:#edf6ff;font:16px/1.55 system-ui;padding:20px}
main{width:min(420px,100%);background:#111f2d;border:1px solid #294052;
border-radius:20px;padding:clamp(20px,6vw,36px)}
b{color:#55dec1;display:flex;align-items:center;gap:10px;font-size:20px}
h1{font-size:24px;margin:24px 0 18px}label{font-size:14px;font-weight:600}
input,button{display:block;width:100%;font:inherit;border-radius:9px;padding:11px 14px}
input{border:1px solid #395064;background:#0a1622;color:inherit;margin:7px 0 14px}
button{background:#55dec1;border:none;color:#062e2a;font-weight:700;cursor:pointer;margin-top:24px}
p{font-size:14px;color:#b6c8db}
[role=alert]{color:#ffa79b}small{display:block;text-align:center;color:#a4b9cc;margin-top:16px}
</style><main>
<b><svg width="30" height="30" viewBox="0 0 30 30" fill="currentColor">
<path d="M5 7H25L15 24Z" stroke="currentColor" stroke-width="2" fill="none"/>
<circle cx="5" cy="7" r="4"/><circle cx="25" cy="7" r="4"/><circle cx="15" cy="24" r="4"/>
</svg>NetProbe</b>
<h1>Đăng nhập vào lab</h1>
<form action="/team/login" method="post">
<label for="password">Mật khẩu nhóm</label>
<input id="password" name="password" type="password" required autofocus
autocomplete="current-password" maxlength="128">
<!--error-->
<button>Đăng nhập</button></form><small>Phiên đăng nhập kéo dài 8 giờ</small>
</main></html>"""


class Team:
    def __init__(self, app, verifier):
        self.sessions = set()
        if verifier:
            salt, digest = Path(verifier).read_text(encoding="ascii").strip().split(":")
            self.salt = bytes.fromhex(salt)
            self.digest = bytes.fromhex(digest)
            app.add_api_route("/team/login", self.page, methods=["GET"])
            app.add_api_route("/team/login", self.login, methods=["POST"])
            app.add_api_route("/team/logout", self.logout, methods=["POST"])
            app.add_api_route("/team/session", self.check, methods=["GET"])

    def page(self):
        return HTMLResponse(LOGIN)

    def verify(self, password):
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), self.salt, 600_000)
        return secrets.compare_digest(digest, self.digest)

    async def login(self, request: Request):
        mime = request.headers.get("content-type", "").split(";")[0]
        if mime != "application/x-www-form-urlencoded":
            raise HTTPException(415)
        body = await request.body()
        if len(body) > 2048:
            raise HTTPException(413)
        form = parse_qs(body.decode("ascii", errors="replace"))
        password = form.get("password", [""])[0]
        if not await asyncio.to_thread(self.verify, password):
            message = '<p role="alert">Mật khẩu nhóm chưa đúng. Vui lòng nhập lại.</p>'
            return HTMLResponse(LOGIN.replace("<!--error-->", message), status_code=401)
        self.sessions.discard(request.cookies.get(COOKIE))
        token = secrets.token_urlsafe(32)
        self.sessions.add(token)
        asyncio.get_running_loop().call_later(TTL, self.sessions.discard, token)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            COOKIE, token, max_age=TTL, httponly=True, secure=True, samesite="strict"
        )
        return response

    async def logout(self, request: Request):
        self.sessions.discard(request.cookies.get(COOKIE))
        response = RedirectResponse("/team/login", status_code=303)
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
        return response

    async def check(self, request: Request):
        return Response(status_code=204 if self.valid(request) else 401)

    def valid(self, connection):
        return connection.cookies.get(COOKIE) in self.sessions
