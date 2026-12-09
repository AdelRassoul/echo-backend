from passlib.context import CryptContext
import secrets
from datetime import datetime, timedelta

# This tells passlib to use bcrypt for hashing
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def hash_password(password: str) -> str:
    return pwd_context.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def generate_token() -> str:
    """Generate a secure random token"""
    return secrets.token_urlsafe(32)

def hash_token(token: str) -> str:
    """Hash a token for storage (same as password hashing)"""
    return hash_password(token)  # Reuse the same bcrypt hashing

def verify_token(plain_token: str, hashed_token: str) -> bool:
    """Verify a token matches its hash"""
    return verify_password(plain_token, hashed_token)