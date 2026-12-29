from sqlalchemy import Column, Date, BigInteger, Text, Boolean, DateTime, Integer, ForeignKey, UniqueConstraint
from sqlalchemy.orm import declarative_base
from datetime import datetime

Base = declarative_base()

class AppUser(Base):
    __tablename__ = "app_user"
    user_id = Column(BigInteger, primary_key=True, autoincrement=True)
    username = Column(Text, nullable=False)
    display_name = Column(Text, nullable=False)
    email = Column(Text, nullable=True)
    password_hash = Column(Text, nullable=False)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    is_verified = Column(Boolean, nullable=False, default=False)
    verification_code = Column(Text, nullable=True)
    verification_code_created_at = Column(DateTime(timezone=True), nullable=True)

class Device(Base):
    __tablename__ = "device"
    device_id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False)
    device_uuid = Column(Text, unique=True, nullable=True)  # <-- ONLY NEW FIELD
    device_name = Column(Text, nullable=False)
    platform = Column(Text, nullable=True)
    first_seen_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    last_seen_at = Column(DateTime(timezone=True), nullable=True)
    revoked = Column(Boolean, nullable=False, default=False)

class OfflineLease(Base):
    __tablename__ = "offline_lease"
    lease_id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False)
    device_id = Column(BigInteger, ForeignKey("device.device_id", ondelete="CASCADE"), nullable=False)
    token_hash = Column(Text, nullable=False, unique=True)
    issued_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked = Column(Boolean, nullable=False, default=False)

class Backup(Base):
    __tablename__ = "backup"
    backup_id = Column(BigInteger, primary_key=True, autoincrement=True)
    user_id = Column(BigInteger, ForeignKey("app_user.user_id", ondelete="CASCADE"), nullable=False)
    device_id = Column(BigInteger, ForeignKey("device.device_id", ondelete="SET NULL"), nullable=True)
    storage_path = Column(Text, nullable=False, unique=True)
    size_bytes = Column(BigInteger, nullable=False)
    sha256 = Column(Text, nullable=False)
    encrypted = Column(Boolean, nullable=False, default=True)
    includes_library = Column(Boolean, nullable=False, default=True)
    app_schema_version = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime(timezone=True), nullable=False, default=datetime.utcnow)

class AiUsage(Base):
    """How many AI requests each user made on each day (UTC). Never what they were about."""
    __tablename__ = "ai_usage"
    user_id = Column(BigInteger, ForeignKey("app_user.user_id", ondelete="CASCADE"), primary_key=True)
    day = Column(Date, primary_key=True)
    used = Column(Integer, nullable=False, default=0)
