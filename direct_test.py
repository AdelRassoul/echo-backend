import asyncio
import asyncpg

async def test_connection():
    # We are hardcoding the URL here to completely bypass the .env file
    db_url = "postgresql://postgres.rswdlixwtguabtmzqhjl:6u7gFrpB08yeoqYK@aws-1-eu-central-1.pooler.supabase.com:5432/postgres?ssl=require"
    
    print("🔥 Attempting direct connection to Supabase...")
    try:
        conn = await asyncpg.connect(db_url)
        print("✅ SUCCESS! Direct connection works perfectly.")
        print("Database version:", await conn.fetchval("SELECT version()"))
        await conn.close()
    except Exception as e:
        print("❌ FAILED!")
        print("Error:", e)

asyncio.run(test_connection())