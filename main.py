from fastapi import FastAPI, HTTPException, Depends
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
async def register(user: UserRegister, db=Depends(get_db)):
    username = user.username.strip()
    email = user.email.lower().strip()
    now = datetime.now(timezone.utc)

    # 1. Check if email exists
    result = await db.execute(select(AppUser).where(AppUser.email == email))
    existing_email = result.scalar_one_or_none()
    
    # 2. If email exists and is verified, hard stop
    if existing_email and existing_email.is_verified:
        raise HTTPException(status_code=400, detail="Email already registered")

    # 3. Check if username exists
    result = await db.execute(select(AppUser).where(AppUser.username == username))
    existing_username = result.scalar_one_or_none()
    
    # 4. If username is taken by a VERIFIED account with a different email, block it
    if existing_username and existing_username.is_verified and existing_username.email != email:
        raise HTTPException(status_code=400, detail="Username already taken")

    code = generate_verification_code()

    # 5. If email exists (unverified), RECLAIM it completely - overwrite everything
    if existing_email:
        existing_email.username = username
        existing_email.display_name = user.display_name
        existing_email.password_hash = hash_password(user.password)
        existing_email.verification_code = code
        existing_email.verification_code_created_at = now
        await db.commit()
        send_verification_email(email, code)
        return {
            "message": "We sent a new verification code to your email.",
            "email": email,
            "needs_verification": True
        }

    # 6. Brand new account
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

    send_verification_email(email, code)

    return {
        "message": "Account created! Check your email for the verification code.",
        "email": email,
        "needs_verification": True
    }


@app.post("/verify-email")
async def verify_email(request: VerifyEmailRequest, db=Depends(get_db)):
    # 1. Normalize email to prevent casing issues
    email = request.email.lower().strip()
    print(f"🔥 DEBUG: Verifying email: {email} with code: {request.code}")
    
    result = await db.execute(select(AppUser).where(AppUser.email == email))
    user = result.scalar_one_or_none()

    if not user:
        print("❌ DEBUG: User not found")
        raise HTTPException(status_code=404, detail="User not found")
    
    if user.is_verified:
        print("✅ DEBUG: Already verified")
        return {"message": "Email already verified!"}

    if user.verification_code != request.code:
        print(f"❌ DEBUG: Code mismatch. DB has: {user.verification_code}")
        raise HTTPException(status_code=400, detail="Invalid verification code")

    # 2. Check expiration
    if user.verification_code_created_at:
        elapsed = (datetime.now(timezone.utc) - user.verification_code_created_at).total_seconds()
        if elapsed > 600:
            print(f"❌ DEBUG: Code expired. Elapsed: {elapsed}s")
            raise HTTPException(status_code=400, detail="Verification code expired. Request a new code.")

    # 3. THE CRITICAL COMMIT BLOCK
    try:
        print("🔥 DEBUG: Attempting to update DB and commit...")
        user.is_verified = True
        user.verification_code = None
        user.verification_code_created_at = None
        
        await db.commit()
        print("✅ SUCCESS: DB commit successful!")
        
    except Exception as e:
        print(f"❌ CRITICAL DB COMMIT ERROR: {type(e).__name__}: {e}")
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")

    return {"message": "Email verified successfully! You can now log in."}


@app.post("/resend-verification")
async def resend_verification(request: ResendCodeRequest, db=Depends(get_db)):
    result = await db.execute(select(AppUser).where(AppUser.email == request.email))
    user = result.scalar_one_or_none()

    if not user:
        return {"message": "If an account exists with this email, a new code has been sent."}

    if user.is_verified:
        return {"message": "Email already verified!"}

    # 60-second cooldown
    if user.verification_code_created_at:
        elapsed = (datetime.now(timezone.utc) - user.verification_code_created_at).total_seconds()
        if elapsed < 60:
            raise HTTPException(
                status_code=429,
                detail=f"Please wait {int(60 - elapsed)} seconds before requesting a new code."
            )

    code = generate_verification_code()
    user.verification_code = code
    user.verification_code_created_at = datetime.now(timezone.utc)
    await db.commit()

    send_verification_email(request.email, code)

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