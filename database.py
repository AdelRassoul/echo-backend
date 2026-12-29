from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
import os
from dotenv import load_dotenv

load_dotenv()

db_url = os.getenv("DATABASE_URL")

if db_url:
    # 1. Clean the string
    db_url = db_url.strip()
    
    # 2. Remove any SSL query params to prevent SQLAlchemy parsing bugs
    db_url = db_url.replace("?ssl=require", "").replace("&ssl=require", "")
    
    # 3. Ensure it uses the asyncpg driver
    if db_url.startswith("postgresql://"):
        db_url = db_url.replace("postgresql://", "postgresql+asyncpg://", 1)


# 4. Pass SSL requirement explicitly via connect_args
engine = create_async_engine(
    db_url, 
    connect_args={"ssl": "require"},
    echo=False
)

AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
