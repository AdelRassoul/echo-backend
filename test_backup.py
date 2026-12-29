"""Backups, sign-in checks and the email code limit, against a real Postgres that you can throw away.

    set TEST_DATABASE_URL=postgresql://user:password@localhost:5432/empty_database
    python test_backup.py

It empties the database it is given, so it refuses any address that is not on this computer.
Supabase Storage is replaced by a stand-in; no email is sent.
"""
import asyncio
import hashlib
import os
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

DB = os.environ.get("TEST_DATABASE_URL", "")
if urlsplit(DB).hostname not in ("localhost", "127.0.0.1"):
    sys.exit("Set TEST_DATABASE_URL to an empty database on this computer.")
os.environ.update(DATABASE_URL=DB, SUPABASE_URL="https://storage.test", SUPABASE_SERVICE_KEY="service-key")

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text

import backup
import main
from database import engine
from models import Base

# ---------- a stand-in for Supabase Storage ----------
fake = FastAPI()
files, buckets, links = {}, {}, {}


def allowed(request):
    return request.headers.get("apikey") == "service-key" and request.headers.get("authorization") == "Bearer service-key"


@fake.api_route("/storage/v1/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def storage(path: str, request: Request):
    token = request.query_params.get("token")
    if request.method == "PUT" and path.startswith("object/upload/sign/"):
        name = path.removeprefix("object/upload/sign/backups/")
        if links.get(token) != ("up", name):
            return JSONResponse({"error": "bad link"}, 400)
        files[name] = (await request.body(), datetime.now(timezone.utc).isoformat())
        return {"Key": path}
    if request.method == "GET" and path.startswith("object/sign/"):
        name = path.removeprefix("object/sign/backups/")
        return Response(files[name][0]) if links.get(token) == ("down", name) else JSONResponse({"error": "bad link"}, 400)
    if not allowed(request):
        return JSONResponse({"error": "no key"}, 403)
    if path == "bucket" and request.method == "GET":
        return list(buckets.values())
    body = await request.json()
    if path == "bucket":
        buckets[body["id"]] = body
        return {"name": body["id"]}
    if path == "object/list/backups":
        return [{"id": n, "name": n.split("/", 1)[1], "created_at": c, "metadata": {"size": len(d)}} for n, (d, c) in files.items() if n.startswith(body["prefix"] + "/")]
    if path == "object/backups" and request.method == "DELETE":
        return [files.pop(n, None) and {"name": n} for n in body["prefixes"]]
    kind, start = ("up", "object/upload/sign/backups/") if "upload" in path else ("down", "object/sign/backups/")
    name = path.removeprefix(start)
    if kind == "down" and name not in files:
        return JSONResponse({"error": "not found"}, 400)
    token = f"t{len(links)}"
    links[token] = (kind, name)
    return {"url" if kind == "up" else "signedURL": f"/{start}{name}?token={token}"}


def ok(message):
    print("✅", message)


async def run():
    async with engine.begin() as c:
        await c.run_sync(Base.metadata.drop_all)
        await c.run_sync(Base.metadata.create_all)
    backup._transport = httpx.ASGITransport(fake)
    codes = {}
    main.send_verification_email = lambda email, code: codes.__setitem__(email, code)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(main.app), base_url="http://api") as http, \
            httpx.AsyncClient(transport=httpx.ASGITransport(fake)) as browser:
        async def post(path, status=200, **body):
            r = await http.post(path, json=body)
            assert r.status_code == status, (path, r.status_code, r.text)
            return r.json()

        async def account(name, device="d"):
            mail = f"{name}@example.com"
            await post("/register", username=name, display_name=name, email=mail, password="pw-" + name)
            await post("/verify-email", email=mail, code=codes[mail])
            return await sign_in(name, device)

        async def sign_in(name, device="d"):
            return (await post("/device/login", username=name, password="pw-" + name, device_uuid=name + device, device_name="حاسوب " + name))["token"]

        # ---------- email code ----------
        await post("/register", username="guess", display_name="g", email="g@example.com", password="x")
        right = codes["g@example.com"]
        for i in range(5):
            await post("/verify-email", 400, email="g@example.com", code="000000" if right != "000000" else "111111")
        await post("/verify-email", 400, email="g@example.com", code=right)
        ok("An email code stops working after five wrong guesses.")

        # ---------- leases, after moving the five copies of the check into one ----------
        a, b = await account("adel"), await account("other")
        await post("/lease/renew", token=a)
        assert (await post("/user/devices", token=a))["devices"][0]["has_active_lease"] is True
        await post("/device/rename", token=a, device_uuid="adeld", new_name="حاسوبي")
        await post("/device/rename", 404, token=a, device_uuid="otherd", new_name="x")
        for bad in ("", "x", "1.x", "999.x", "0.x", "99999999999999999999999.x", a[:-1] + ("A" if a[-1] != "A" else "B")):
            for path, extra in (("/lease/renew", {}), ("/device/revoke", {}), ("/user/devices", {}), ("/backup/list", {}), ("/backup/start", {"size_bytes": 1})):
                await post(path, 401, token=bad, **extra)
        spare = await sign_in("adel", "2")
        await post("/device/revoke-by-uuid", token=a, device_uuid="adel2")
        await post("/lease/renew", 401, token=spare)
        gone = await sign_in("adel", "3")
        await post("/device/revoke", token=gone)
        await post("/backup/list", 401, token=gone)
        assert (await http.post("/admin/cleanup-leases")).status_code == 404
        ended = await sign_in("adel", "4")
        async with engine.begin() as c:
            await c.execute(text("UPDATE offline_lease SET expires_at = now() - interval '1 hour' WHERE lease_id = :i"), {"i": int(ended.split(".")[0])})
        await post("/backup/list", 401, token=ended)
        await post("/device/revoke", token=ended)
        ok("Every signed-in address checks the lease; ended ones can still log out.")

        # ---------- backups ----------
        async def upload(token, data, status=200, claim=None, **extra):
            s = await post("/backup/start", token=token, size_bytes=len(data))
            assert (await browser.put(s["upload_url"], content=data)).status_code == 200
            return s, await post("/backup/finish", status, token=token, storage_path=s["storage_path"], size_bytes=claim or len(data),
                                 sha256=hashlib.sha256(data).hexdigest(), includes_library=True, app_schema_version=7, **extra)

        secret = os.urandom(5000)
        start, made = await upload(a, secret)
        assert buckets["backups"]["public"] is False and buckets["backups"]["file_size_limit"] == backup.MAX_FILE
        seen = await post("/backup/list", token=a)
        assert len(seen["backups"]) == 1 and seen["used_bytes"] == 5000 and seen["backups"][0]["device_name"] == "حاسوبي" and "storage_path" not in seen["backups"][0]
        d = await post("/backup/download", token=a, backup_id=made["backup_id"])
        assert (await browser.get(d["download_url"])).content == secret and d["sha256"] == hashlib.sha256(secret).hexdigest()
        ok("A backup goes up and comes back byte for byte, through a private folder.")

        assert (await post("/backup/list", token=b))["backups"] == []
        await post("/backup/download", 404, token=b, backup_id=made["backup_id"])
        await post("/backup/delete", 404, token=b, backup_id=made["backup_id"])
        for path in (start["storage_path"], "../x", f"{start['storage_path']}\n"):
            await post("/backup/finish", 400, token=b, storage_path=path, size_bytes=5000, sha256="0" * 64, includes_library=True, app_schema_version=7)
        await post("/backup/finish", 409, token=a, storage_path=start["storage_path"], size_bytes=5000, sha256="0" * 64, includes_library=True, app_schema_version=7)
        await upload(a, b"half", 400, claim=8)
        ok("Nobody reaches another account's backup, and a partial upload is not listed.")

        await post("/backup/start", 413, token=a, size_bytes=backup.MAX_FILE + 1)
        backup.USER_QUOTA = 12000
        first, second = [await post("/backup/start", token=a, size_bytes=5000) for _ in range(2)]
        for s in (first, second):
            await browser.put(s["upload_url"], content=secret)
        done = await asyncio.gather(*(http.post("/backup/finish", json=dict(token=a, storage_path=s["storage_path"], size_bytes=5000, sha256="0" * 64, includes_library=False, app_schema_version=7)) for s in (first, second)))
        assert sorted(r.status_code for r in done) == [200, 413] and (await post("/backup/list", token=a))["used_bytes"] == 10000
        ok("The space limit holds, even for two uploads at the same moment.")

        left = f"{start['storage_path'].split('/')[0]}/{'a' * 32}.enc"
        files[left] = (b"x", (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat())
        await post("/backup/start", token=a, size_bytes=10)
        assert left not in files and start["storage_path"] in files
        await post("/backup/delete", token=a, backup_id=made["backup_id"])
        assert start["storage_path"] not in files and len((await post("/backup/list", token=a))["backups"]) == 1
        os.environ["SUPABASE_SERVICE_KEY"] = "wrong"
        r = await post("/backup/start", 502, token=a, size_bytes=10)
        assert r["detail"] == {"code": "STORAGE_UNAVAILABLE"}
        del os.environ["SUPABASE_SERVICE_KEY"]
        assert (await post("/backup/start", 503, token=a, size_bytes=10))["detail"]["code"] == "BACKUP_NOT_CONFIGURED"
        ok("Abandoned uploads are cleared, deleting is complete, and storage errors stay private.")
    await engine.dispose()


asyncio.run(run())
print("\n🎉 ALL BACKUP TESTS PASSED")
