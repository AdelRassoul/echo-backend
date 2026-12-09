from fastapi import FastAPI, HTTPException, Depends
from sqlalchemy import select
from pydantic import BaseModel, EmailStr
from database import AsyncSessionLocal
from models import AppUser
from security import hash_password, verify_password
from models import Device, OfflineLease
from security import generate_token, hash_token, verify_token
from datetime import datetime, timedelta, timezone
from fastapi.middleware.cors import CORSMiddleware
from email_service import generate_verification_code, send_verification_email


app = FastAPI()
app.add_middleware(
       CORSMiddleware,
       allow_origins=[
           "https://echo-mu-beryl.vercel.app",
           "http://localhost:5173"
       ],
       allow_credentials=True,
       allow_methods=["*"],  # Allows GET, POST, PUT, DELETE, etc.
       allow_headers=["*"],  # Allows all headers (like Authorization)
   )

@app.get("/")
def read_root():
  return {"message": "Echo Backend is running!"}

# Helper to get a database session
async def get_db():
    async with AsyncSessionLocal() as session:
        yield session

# What the registration request should look like
class UserRegister(BaseModel):
    username: str
    display_name: str
    email: str | None = None
    password: str

@app.get("/health")
def health_check():
    return {"status": "ok"}

@app.post("/register")
async def register(user: UserRegister, db=Depends(get_db)):
    # 1. Check if username exists
    result = await db.execute(select(AppUser).where(AppUser.username == user.username))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Username already taken")
    
    # 2. Check if email exists
    if user.email:
        result = await db.execute(select(AppUser).where(AppUser.email == user.email))
        if result.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="Email already registered")

    # 3. Generate verification code
    code = generate_verification_code()
    print(f"🔥 DEBUG: Verification code for {user.email} is {code}") # Print to terminal just in case!

    # 4. Hash password and create user
    new_user = AppUser(
        username=user.username,
        display_name=user.display_name,
        email=user.email,
        password_hash=hash_password(user.password),
        is_verified=False,
        verification_code=code
    )
    
    db.add(new_user)
    await db.commit()
    await db.refresh(new_user)

    # 5. Send the email!
    if user.email:
        send_verification_email(user.email, code)

    return {"message": "User registered! Please check your email for the verification code.", "user_id": new_user.user_id}


class UserLogin(BaseModel):
    username: str
    password: str

@app.post("/login")
async def login(user: UserLogin, db=Depends(get_db)):
    # 1. Find the user by username
    result = await db.execute(select(AppUser).where(AppUser.username == user.username))
    db_user = result.scalar_one_or_none()
    
    # If user doesn't exist, or password is wrong, return the same generic error for security
    if not db_user or not verify_password(user.password, db_user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid username or password")
        
    return {"message": "Login successful!"}

class DeviceLogin(BaseModel):
    username: str
    password: str
    device_name: str

class TokenData(BaseModel):
    token: str

@app.post("/device/login")
async def device_login(device_data: DeviceLogin, db=Depends(get_db)):
    # 1. Verify user credentials
    result = await db.execute(select(AppUser).where(AppUser.username == device_data.username))
    db_user = result.scalar_one_or_none()
    
    if not db_user or not verify_password(device_data.password, db_user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid username or password")
    
    # 2. Find or create the device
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
    
    # 3. Create lease first so we get an ID
    secret_part = generate_token()
    
    lease = OfflineLease(
        user_id=db_user.user_id,
        device_id=device.device_id,
        token_hash="temp", 
        expires_at=datetime.now(timezone.utc) + timedelta(hours=24)
    )
    db.add(lease)
    await db.commit() # Now lease.lease_id is created
    
    # 4. Combine ID and secret, then hash the secret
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
    # 1. Extract the ID and secret from the token
    try:
        lease_id_str, secret_part = token_data.token.split(".", 1)
        lease_id = int(lease_id_str)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid token format")
        
    # 2. Find the lease by ID
    result = await db.execute(select(OfflineLease).where(OfflineLease.lease_id == lease_id))
    lease = result.scalar_one_or_none()
    
    # 3. Check if lease exists, is not revoked, and secret matches
    if not lease or lease.revoked or not verify_token(secret_part, lease.token_hash):
        raise HTTPException(status_code=401, detail="Invalid or revoked token")
    
    # 4. Check if lease is expired
    if lease.expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Token expired")
    
    # 5. Extend expiration by 24 hours
    lease.expires_at = datetime.now(timezone.utc) + timedelta(hours=24)
    await db.commit()
    
    return {
        "message": "Lease renewed",
        "new_expires_at": lease.expires_at.isoformat()
    }

@app.post("/device/revoke")
async def revoke_device(token_data: TokenData, db=Depends(get_db)):
    # 1. Extract the ID and secret from the token
    try:
        lease_id_str, secret_part = token_data.token.split(".", 1)
        lease_id = int(lease_id_str)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=401, detail="Invalid token format")
        
    # 2. Find the lease by ID
    result = await db.execute(select(OfflineLease).where(OfflineLease.lease_id == lease_id))
    lease = result.scalar_one_or_none()
    
    # 3. Check if lease exists and secret matches
    # (Notice we don't check expiration here - even if it's expired, we allow revoking it to clean up!)
    if not lease or not verify_token(secret_part, lease.token_hash):
        raise HTTPException(status_code=401, detail="Invalid token")
    
    # 4. Revoke the lease
    lease.revoked = True
    await db.commit()
    
    return {"message": "Device successfully logged out and token revoked"}




class VerifyEmailRequest(BaseModel):
    email: EmailStr
    code: str

@app.post("/verify-email")
async def verify_email(request: VerifyEmailRequest, db=Depends(get_db)):
    # 1. Find the user
    result = await db.execute(select(AppUser).where(AppUser.email == request.email))
    user = result.scalar_one_or_none()
    
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.is_verified:
        return {"message": "Email already verified!"}
        
    # 2. Check the code
    if user.verification_code != request.code:
        raise HTTPException(status_code=400, detail="Invalid verification code")
        
    # 3. Mark as verified and clear the code
    user.is_verified = True
    user.verification_code = None 
    await db.commit()
    
    return {"message": "Email verified successfully! You can now log in."}