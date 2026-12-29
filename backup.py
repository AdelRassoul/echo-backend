"""Encrypted backups.

The browser encrypts before anything leaves the computer, and sends the result straight to
Supabase Storage through a short-lived link. This server only hands out those links and keeps
a list: it never sees the passphrase, the titles, or the text.
"""
import os
import re
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from database import get_db
from leases import lease_for
from models import Backup, Device

router = APIRouter(prefix="/backup")

BUCKET = "backups"
MAX_FILE = 50 * 1024 * 1024        # the free plan's limit for one file
USER_QUOTA = 100 * 1024 * 1024     # the free plan has 1 GB for everyone
LINK_SECONDS = 600
UNFINISHED_AFTER = timedelta(hours=3)   # signed upload links last two hours

_transport = None    # tests put a stand-in for Supabase here
_bucket_ready = False


class TokenBody(BaseModel):
    token: str


class StartBody(TokenBody):
    size_bytes: int = Field(gt=0)


class FinishBody(TokenBody):
    storage_path: str
    size_bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    includes_library: bool
    app_schema_version: int = Field(gt=0, lt=100000)


class OneBackup(TokenBody):
    backup_id: int = Field(gt=0, lt=2 ** 63)


async def storage(method, path, **kwargs):
    """One call to Supabase Storage. Its own error text goes to the log, not to the user."""
    url, key = os.getenv("SUPABASE_URL", "").strip().rstrip("/"), os.getenv("SUPABASE_SERVICE_KEY", "").strip()
    if not url or not key:
        raise HTTPException(status_code=503, detail={"code": "BACKUP_NOT_CONFIGURED"})
    try:
        async with httpx.AsyncClient(timeout=30, transport=_transport) as client:
            r = await client.request(method, f"{url}/storage/v1{path}", headers={"apikey": key, "Authorization": f"Bearer {key}"}, **kwargs)
    except httpx.HTTPError as e:
        print(f"Storage unreachable: {type(e).__name__}")
        raise HTTPException(status_code=502, detail={"code": "STORAGE_UNAVAILABLE"})
    if r.status_code >= 400:
        print(f"Storage error {r.status_code} on {method} {path.split('?')[0]}: {r.text[:200]}")
        raise HTTPException(status_code=502, detail={"code": "STORAGE_UNAVAILABLE"})
    return r.json()


def public_link(relative):
    return f"{os.getenv('SUPABASE_URL', '').strip().rstrip('/')}/storage/v1{relative}"


async def ensure_bucket():
    global _bucket_ready
    if not _bucket_ready:
        if not any(b.get("id") == BUCKET for b in await storage("GET", "/bucket")):
            await storage("POST", "/bucket", json={"id": BUCKET, "name": BUCKET, "public": False, "file_size_limit": MAX_FILE})
        _bucket_ready = True


async def stored_files(user_id):
    """What is really in this user's folder: {path: (size, uploaded at)}"""
    items = await storage("POST", f"/object/list/{BUCKET}", json={"prefix": str(user_id), "limit": 1000, "offset": 0})
    return {f"{user_id}/{i['name']}": ((i.get("metadata") or {}).get("size", 0), i.get("created_at")) for i in items if i.get("id")}


async def remove(paths):
    if paths:
        await storage("DELETE", f"/object/{BUCKET}", json={"prefixes": paths})


async def used_bytes(db, user_id):
    return int((await db.execute(select(func.coalesce(func.sum(Backup.size_bytes), 0)).where(Backup.user_id == user_id))).scalar_one())


def check_room(size, used):
    if size > MAX_FILE:
        raise HTTPException(status_code=413, detail={"code": "BACKUP_TOO_LARGE", "limit": MAX_FILE})
    if used + size > USER_QUOTA:
        raise HTTPException(status_code=413, detail={"code": "BACKUP_QUOTA", "limit": USER_QUOTA, "used": used})


@router.post("/start")
async def start(body: StartBody, db=Depends(get_db)):
    """A link that accepts one file, for the browser to upload to."""
    user_id = (await lease_for(body.token, db)).user_id
    check_room(body.size_bytes, await used_bytes(db, user_id))
    await ensure_bucket()

    # Files whose upload was never finished would fill the space unseen.
    known = set((await db.execute(select(Backup.storage_path).where(Backup.user_id == user_id))).scalars())
    old = (datetime.now(timezone.utc) - UNFINISHED_AFTER).isoformat()
    await remove([p for p, (_, created) in (await stored_files(user_id)).items() if p not in known and created and created < old])

    path = f"{user_id}/{uuid.uuid4().hex}.enc"
    signed = await storage("POST", f"/object/upload/sign/{BUCKET}/{path}", json={})
    return {"storage_path": path, "upload_url": public_link(signed["url"])}


@router.post("/finish")
async def finish(body: FinishBody, db=Depends(get_db)):
    """Lists the backup, after checking that the whole file has arrived."""
    lease = await lease_for(body.token, db)
    if not re.fullmatch(rf"{lease.user_id}/[0-9a-f]{{32}}\.enc", body.storage_path):
        raise HTTPException(status_code=400, detail={"code": "BACKUP_INCOMPLETE"})
    size, _ = (await stored_files(lease.user_id)).get(body.storage_path, (None, None))
    if size != body.size_bytes:
        raise HTTPException(status_code=400, detail={"code": "BACKUP_INCOMPLETE"})

    # One at a time for each user, or two uploads together could pass the limit.
    await db.execute(text("SELECT pg_advisory_xact_lock(:u)"), {"u": lease.user_id})
    if (await db.execute(select(Backup.backup_id).where(Backup.storage_path == body.storage_path))).scalar_one_or_none():
        raise HTTPException(status_code=409, detail={"code": "BACKUP_INCOMPLETE"})
    try:
        check_room(size, await used_bytes(db, lease.user_id))
    except HTTPException:
        await remove([body.storage_path])
        raise
    row = Backup(user_id=lease.user_id, device_id=lease.device_id, storage_path=body.storage_path, size_bytes=size, sha256=body.sha256, encrypted=True,
                 includes_library=body.includes_library, app_schema_version=body.app_schema_version, created_at=datetime.now(timezone.utc))
    db.add(row)
    await db.commit()
    return {"backup_id": row.backup_id}


@router.post("/list")
async def list_backups(body: TokenBody, db=Depends(get_db)):
    lease = await lease_for(body.token, db)
    rows = (await db.execute(
        select(Backup, Device.device_name).outerjoin(Device, Device.device_id == Backup.device_id)
        .where(Backup.user_id == lease.user_id).order_by(Backup.created_at.desc()))).all()
    return {
        "backups": [{"backup_id": b.backup_id, "size_bytes": b.size_bytes, "includes_library": b.includes_library,
                     "created_at": b.created_at.isoformat(), "device_name": name} for b, name in rows],
        "used_bytes": sum(b.size_bytes for b, _ in rows), "quota_bytes": USER_QUOTA, "max_file_bytes": MAX_FILE}


async def own_backup(body, db):
    lease = await lease_for(body.token, db)
    row = (await db.execute(select(Backup).where(Backup.backup_id == body.backup_id, Backup.user_id == lease.user_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail={"code": "BACKUP_NOT_FOUND"})
    return row


@router.post("/download")
async def download(body: OneBackup, db=Depends(get_db)):
    row = await own_backup(body, db)
    signed = await storage("POST", f"/object/sign/{BUCKET}/{row.storage_path}", json={"expiresIn": LINK_SECONDS})
    return {"download_url": public_link(signed["signedURL"]), "sha256": row.sha256, "size_bytes": row.size_bytes}


@router.post("/delete")
async def delete(body: OneBackup, db=Depends(get_db)):
    row = await own_backup(body, db)
    await remove([row.storage_path])   # the file first: a listed backup without a file is easier to notice than the reverse
    await db.delete(row)
    await db.commit()
    return {"message": "Backup deleted"}
