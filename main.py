from fastapi import FastAPI, HTTPException, Depends, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, delete
from pydantic import BaseModel, EmailStr
from datetime import datetime, timedelta, timezone

from database import AsyncSessionLocal
from models import AppUser, Device, OfflineLease
from security import (
    hash_password, verify_password,
    generate_token, hash_token, verify_token
)
from email_service import generate_verification_code, send_verification_email


# =============================================================================
# APP SETUP
# =============================================================================
app = FastAPI(title="Echo Cloud Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://echo-mu-beryl.vercel.app",
        "http://localhost:5173"
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =============================================================================
# HELPERS
# =============================================================================
async def get_db():
    async with AsyncSessionLocal() as session:
        yield session


# =============================================================================
# PYDANTIC MODELS
# =============================================================================
class UserRegister(BaseModel):
    username: str
    display_name: str
    email: EmailStr
    password: str


class UserLogin(BaseModel):
    username: str
    password: str


class DeviceLogin(BaseModel):
    username: str
    password: str
    device_uuid: str
    device_name: str
    platform: str | None = None


class TokenData(BaseModel):
    token: str


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: str


class ResendCodeRequest(BaseModel):
    email: EmailStr


class DeviceRename(BaseModel):
    token: str
    device_uuid: str
    new_name: str


class DeviceRevokeByUUID(BaseModel):
    token: str
    device_uuid: str


# =============================================================================
# PUBLIC ROUTES
# =============================================================================
@app.get("/")
def read_root():
    return {"message": "Echo Backend is running!"}


@app.get("/health")
def health_check():
    return {"status": "ok"}


# =============================================================================
# REGISTRATION & EMAIL VERIFICATION
# =============================================================================
@app.post("/register")
async def register(
    user: UserRegister,
    db=Depends(get_db),
    background_tasks: BackgroundTasks = BackgroundTasks()
):
    username = user.username.strip()
    email = user.email.lower().strip()
    now = datetime.now(timezone.utc)

    # 1. Check email
    result = await db.execute(select(AppUser).where(AppUser.email == email))
    existing_email = result.scalar_one_or_none()

    if existing_email and existing_email.is_verified:
        raise HTTPException(status_code=400, detail="Email already registered")

    # 2. Check username
    result = await db.execute(select(AppUser).where(AppUser.username == username))
    existing_username = result.scalar_one_or_none()

    if existing_username and existing_username.is_verified and existing_username.email != email:
        raise HTTPException(status_code=400, detail="Username already taken")

    code = generate_verification_code()

    # 3. Reclaim unverified email
    if existing_email:
        existing_email.username = username
        existing_email.display_name = user.display_name
        existing_email.password_hash = hash_password(user.password)
        existing_email.verification_code = code
        existing_email.verification_code_created_at = now
        await db.commit()
        background_tasks.add_task(send_verification_email, email, code)
        return {
            "message": "We sent a new verification code to your email.",
            "email": email,
            "needs_verification": True
        }

    # 4. Free up unverified username squatter
    if existing_username and not existing_username.is_verified:
        await db.delete(existing_username)
        await db.flush()

    # 5. Brand new account
    new_user = AppUser(
        username=username,
        display_name=user.display_name,
        email=email,
        password_hash=hash_password(user.password),
        is_verified=False,
        verification_code=code,
        verification_code_created_at=now
    )
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    background_tasks.add_task(send_verification_email, email, code)
    return {
        "message": "Account created! Check your email for the verification code.",
        "email": email,
        "needs_verification": True
    }


@app.post("/verify-email")
async def verify_email(request: VerifyEmailRequest, db=Depends(get_db)):
    email = request.email.lower().strip()

    result = await db.execute(select(AppUser).where(AppUser.email == email))
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.is_verified:
        return {"message": "Email already verified!"}

    if user.verification_code != request.code:
        raise HTTPException(status_code=400, detail="Invalid verification code")

    if user.verification_code_created_at:
        created_at = user.verification_code_created_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)

        elapsed = (datetime.now(timezone.utc) - created_at).total_seconds()
        if elapsed > 600:
            raise HTTPException(status_code=400, detail="Verification code expired. Request a new code.")

    try:
        user.is_verified = True
        user.verification_code = None
        user.verification_code_created_at = None
        await db.commit()
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail="Database error during verification.")

    return {"message": "Email verified successfully! You can now log in."}


@app.post("/resend-verification")
async def resend_verification(
    request: ResendCodeRequest,
    db=Depends(get_db),
    background_tasks: BackgroundTasks = BackgroundTasks()
):
    email = request.email.lower().strip()

    result = await db.execute(select(AppUser).where(AppUser.email == email))
    user = result.scalar_one_or_none()

    if not user:
        return {"message": "If an account exists with this email, a new code has been sent."}
    if user.is_verified:
        return {"message": "Email already verified!"}

    if user.verification_code_created_at:
        created_at = user.verification_code_created_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)

        elapsed = (datetime.now(timezone.utc) - created_at).total_seconds()
        if elapsed < 60:
            raise HTTPException(
                status_code=429,
                detail=f"Please wait {int(60 - elapsed)} seconds before requesting a new code."
            )

    code = generate_verification_code()
    user.verification_code = code
    user.verification_code_created_at = datetime.now(timezone.utc)

    try:
        await db.commit()
        background_tasks.add_task(send_verification_email, email, code)
    except Exception as e:
        await db.rollback()
        raise HTTPException(status_code=500, detail="Database error. Please try again.")

    return {"message": "If an account exists with this email, a new code has been sent."}


# =============================================================================
# LOGIN (gated on email verification)
# =============================================================================
@app.post("/login")
async def login(user: UserLogin, db=Depends(get_db)):
    result = await db.execute(select(AppUser).where(AppUser.username == user.username))
    db_user = result.scalar_one_or_none()

    if not db_user or not verify_password(user.password, db_user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid username or password")

    if not db_user.is_verified:
        raise HTTPException(
            status_code=403,
            detail={"code": "EMAIL_NOT_VERIFIED", "email": db_user.email}
        )

    return {"message": "Login successful!"}


# =============================================================================
# DEVICE LOGIN / LEASE / REVOKE
# =============================================================================
@app.post("/device/login")
async def device_login(device_data: DeviceLogin, db=Depends(get_db)):
    result = await db.execute(select(AppUser).where(AppUser.username == device_data.username))
    db_user = result.scalar_one_or_none()

    if not db_user or not verify_password(device_data.password, db_user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid username or password")

    if not db_user.is_verified:
        raise HTTPException(
            status_code=403,
            detail={"code": "EMAIL_NOT_VERIFIED", "email": db_user.email}
        )

    now = datetime.now(timezone.utc)

    # Find device by UUID (per-user)
    result = await db.execute(
        select(Device).where(
            Device.user_id == db_user.user_id,
            Device.device_uuid == device_data.device_uuid
        )
    )
    device = result.scalar_one_or_none()

    if not device:
        # Check if this UUID is already used by a DIFFERENT user.
        # If so, generate a fresh UUID for this user to avoid a database UniqueViolation.
        import uuid
        result_check = await db.execute(select(Device).where(Device.device_uuid == device_data.device_uuid))
        if result_check.scalar_one_or_none():
            final_device_uuid = str(uuid.uuid4()) # Collision! Generate new one.
        else:
            final_device_uuid = device_data.device_uuid

        # New device for this user
        device = Device(
            user_id=db_user.user_id,
            device_uuid=final_device_uuid,
            device_name=device_data.device_name,
            platform=device_data.platform,
            first_seen_at=now,
            last_seen_at=now,
            revoked=False
        )
        db.add(device)
        await db.flush()
    else:
        # Existing device for this user — update friendly name, platform, and last_seen
        device.device_name = device_data.device_name
        if device_data.platform:
            device.platform = device_data.platform
        device.last_seen_at = now
        device.revoked = False

    # Create lease
    secret_part = generate_token()
    lease = OfflineLease(
        user_id=db_user.user_id,
        device_id=device.device_id,
        token_hash="temp",
        issued_at=now,
        expires_at=now + timedelta(hours=24),
        revoked=False
    )
    db.add(lease)
    await db.commit()

    plain_token = f"{lease.lease_id}.{secret_part}"
    lease.token_hash = hash_token(secret_part)
    await db.commit()

    return {
        "message": "Device login successful",
        "user_id": db_user.user_id,
        "token": plain_token,
        "expires_at": lease.expires_at.isoformat(),
        "device_uuid": device.device_uuid,
        "device_name": device.device_name
    }


@app.post("/lease/renew")
async def renew_lease(token_data: TokenData, db=Depends(get_db)):
    try:
        lease_id_str, secret_part = token_data.token.split(".", 1)
        lease_id = int(lease_id_str)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid token format")

    result = await db.execute(select(OfflineLease).where(OfflineLease.lease_id == lease_id))
    lease = result.scalar_one_or_none()

    if not lease or lease.revoked or not verify_token(secret_part, lease.token_hash):
        raise HTTPException(status_code=401, detail="Invalid or revoked token")

    if lease.expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Token expired")

    now = datetime.now(timezone.utc)
    lease.expires_at = now + timedelta(hours=24)

    # Also update the device's last_seen_at
    result = await db.execute(select(Device).where(Device.device_id == lease.device_id))
    device = result.scalar_one_or_none()
    if device:
        device.last_seen_at = now

    await db.commit()

    return {
        "message": "Lease renewed",
        "new_expires_at": lease.expires_at.isoformat()
    }


@app.post("/device/revoke")
async def revoke_device(token_data: TokenData, db=Depends(get_db)):
    """Full logout - deletes the lease from database (for guest/shared devices)"""
    try:
        lease_id_str, secret_part = token_data.token.split(".", 1)
        lease_id = int(lease_id_str)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid token format")

    result = await db.execute(select(OfflineLease).where(OfflineLease.lease_id == lease_id))
    lease = result.scalar_one_or_none()

    if not lease or not verify_token(secret_part, lease.token_hash):
        raise HTTPException(status_code=401, detail="Invalid token")

    # Actually DELETE the lease from the database
    await db.delete(lease)
    await db.commit()

    return {"message": "Device logged out and lease deleted"}


# =============================================================================
# DEVICE MANAGEMENT
# =============================================================================
@app.post("/user/devices")
async def get_user_devices(token_data: TokenData, db=Depends(get_db)):
    """Get all devices for the authenticated user"""
    try:
        lease_id_str, secret_part = token_data.token.split(".", 1)
        lease_id = int(lease_id_str)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid token format")

    result = await db.execute(select(OfflineLease).where(OfflineLease.lease_id == lease_id))
    lease = result.scalar_one_or_none()

    if not lease or lease.revoked or not verify_token(secret_part, lease.token_hash):
        raise HTTPException(status_code=401, detail="Invalid token")

    if lease.expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Token expired")

    result = await db.execute(
        select(Device).where(Device.user_id == lease.user_id)
    )
    devices = result.scalars().all()

    device_list = []
    for device in devices:
        # Most recent active lease for this device
        result = await db.execute(
            select(OfflineLease).where(
                OfflineLease.device_id == device.device_id,
                OfflineLease.revoked == False,
                OfflineLease.expires_at > datetime.now(timezone.utc)
            ).order_by(OfflineLease.expires_at.desc()).limit(1)
        )
        active_lease = result.scalar_one_or_none()

        device_list.append({
            "device_uuid": device.device_uuid,
            "device_name": device.device_name,
            "platform": device.platform,
            "first_seen_at": device.first_seen_at.isoformat() if device.first_seen_at else None,
            "last_seen_at": device.last_seen_at.isoformat() if device.last_seen_at else None,
            "revoked": device.revoked,
            "has_active_lease": active_lease is not None,
            "lease_expires_at": active_lease.expires_at.isoformat() if active_lease else None
        })

    return {"devices": device_list}


@app.post("/device/rename")
async def rename_device(request: DeviceRename, db=Depends(get_db)):
    """Rename a device (user-friendly name only)"""
    token_data = TokenData(token=request.token)
    
    try:
        lease_id_str, secret_part = token_data.token.split(".", 1)
        lease_id = int(lease_id_str)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid token format")

    result = await db.execute(select(OfflineLease).where(OfflineLease.lease_id == lease_id))
    lease = result.scalar_one_or_none()

    if not lease or lease.revoked or not verify_token(secret_part, lease.token_hash):
        raise HTTPException(status_code=401, detail="Invalid token")

    if lease.expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Token expired")

    result = await db.execute(
        select(Device).where(
            Device.user_id == lease.user_id,
            Device.device_uuid == request.device_uuid
        )
    )
    device = result.scalar_one_or_none()

    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    device.device_name = request.new_name
    await db.commit()

    return {"message": f"Device renamed to '{request.new_name}'"}


@app.post("/device/revoke-by-uuid")
async def revoke_device_by_uuid(request: DeviceRevokeByUUID, db=Depends(get_db)):
    """Revoke a specific device by UUID - deletes all leases for that device"""
    token_data = TokenData(token=request.token)
    
    try:
        lease_id_str, secret_part = token_data.token.split(".", 1)
        lease_id = int(lease_id_str)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid token format")

    result = await db.execute(select(OfflineLease).where(OfflineLease.lease_id == lease_id))
    lease = result.scalar_one_or_none()

    if not lease or not verify_token(secret_part, lease.token_hash):
        raise HTTPException(status_code=401, detail="Invalid token")

    if lease.expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Token expired")

    result = await db.execute(
        select(Device).where(
            Device.user_id == lease.user_id,
            Device.device_uuid == request.device_uuid
        )
    )
    device = result.scalar_one_or_none()

    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    # DELETE all leases for this device
    result = await db.execute(
        select(OfflineLease).where(OfflineLease.device_id == device.device_id)
    )
    device_leases = result.scalars().all()

    for device_lease in device_leases:
        await db.delete(device_lease)

    device.revoked = True
    await db.commit()

    return {"message": "Device revoked and all leases deleted"}


# =============================================================================
# LEASE CLEANUP
# =============================================================================
@app.post("/admin/cleanup-leases")
async def cleanup_leases(db=Depends(get_db)):
    """Clean up old leases (call via cron job or manually)"""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=7)

    result = await db.execute(
        delete(OfflineLease).where(OfflineLease.expires_at < cutoff)
    )
    deleted_count = result.rowcount

    await db.commit()

    return {
        "message": f"Cleaned up {deleted_count} expired leases",
        "deleted_count": deleted_count
    }