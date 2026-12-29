"""Who is asking? Every signed-in request carries a lease token: "lease_id.secret"."""
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select

from models import OfflineLease
from security import verify_token


async def lease_for(token: str, db, allow_ended: bool = False) -> OfflineLease:
    """The lease behind a token, or 401. allow_ended is for logging out, which must always work."""
    try:
        lease_id, secret = token.split(".", 1)
        lease_id = int(lease_id)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid token format")
    if not 0 < lease_id < 2 ** 63:
        raise HTTPException(status_code=401, detail="Invalid token format")

    lease = (await db.execute(select(OfflineLease).where(OfflineLease.lease_id == lease_id))).scalar_one_or_none()
    if not lease or not verify_token(secret, lease.token_hash) or (lease.revoked and not allow_ended):
        raise HTTPException(status_code=401, detail="Invalid or revoked token")
    if lease.expires_at < datetime.now(timezone.utc) and not allow_ended:
        raise HTTPException(status_code=401, detail="Token expired")
    return lease
