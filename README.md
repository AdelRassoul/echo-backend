# Echo cloud service

Accounts, devices, encrypted backups and the requests to the writing AI, for [Echo](https://echo-mu-beryl.vercel.app). FastAPI and PostgreSQL. It never receives a project in readable form: a backup arrives already encrypted, and an AI request holds only what the writer sent.

## Run

```
pip install -r requirements.txt
uvicorn main:app --reload
```

Settings are read from a `.env` file, which is never committed. `.env.example` lists them. The tables are created at the first start.

## Structure

| File | Contents |
|---|---|
| `main.py` | Registration, email verification, login, devices, leases |
| `leases.py`, `security.py` | Checking a lease, password hashing |
| `backup.py` | Encrypted backups: upload and download links, quota |
| `ai.py` | Writing help, daily limits, a writer's own key, web passages, books checked in Google Books and Open Library |
| `email_service.py` | Verification emails (Brevo) |
| `models.py`, `database.py` | Tables and connection |

## Test

Each test needs an empty PostgreSQL database; no outside service is called.

```
TEST_DATABASE_URL=postgresql://user:password@localhost:5432/echo_test python test_ai.py
```

The same for `test_devices.py` and `test_backup.py`.
