from fastapi import FastAPI, HTTPException, Depends, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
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
    device_name: str


class TokenData(BaseModel):
    token: str


class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: str


class ResendCodeRequest(BaseModel):
    email: EmailStr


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

    # 3. Reclaim unverified email (overwrites everything)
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

    # 4. Free up unverified username squatter (prevents DB Unique Constraint crash)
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

    # Check expiration (with timezone safety)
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

    # 60-second cooldown (with timezone safety)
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

    # Find or create the device
    result = await db.execute(
        select(Device).where(
            Device.user_id == db_user.user_id,
            Device.device_name == device_data.device_name
        )
    )
    device = result.scalar_one_or_none()

    if not device:
        device = Device(
            user_id=db_user.user_id,
            device_name=device_data.device_name
        )
        db.add(device)
        await db.flush()

    # Create lease
    secret_part = generate_token()
    lease = OfflineLease(
        user_id=db_user.user_id,
        device_id=device.device_id,
        token_hash="temp",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=24)
    )
    db.add(lease)
    await db.commit()

    plain_token = f"{lease.lease_id}.{secret_part}"
    lease.token_hash = hash_token(secret_part)
    await db.commit()

    return {
        "message": "Device login successful",
        "token": plain_token,
        "expires_at": lease.expires_at.isoformat()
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

    lease.expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
    await db.commit()

    return {
        "message": "Lease renewed",
        "new_expires_at": lease.expires_at.isoformat()
    }


@app.post("/device/revoke")
async def revoke_device(token_data: TokenData, db=Depends(get_db)):
    try:
        lease_id_str, secret_part = token_data.token.split(".", 1)
        lease_id = int(lease_id_str)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid token format")

    result = await db.execute(select(OfflineLease).where(OfflineLease.lease_id == lease_id))
    lease = result.scalar_one_or_none()

    if not lease or not verify_token(secret_part, lease.token_hash):
        raise HTTPException(status_code=401, detail="Invalid token")

    lease.revoked = True
    await db.commit()

    return {"message": "Device successfully logged out and token revoked"}