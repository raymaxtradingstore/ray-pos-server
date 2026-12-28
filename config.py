import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

def _normalize_db_url(url: str) -> str:
    # Hosting providers sometimes give postgres:// or postgresql://
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://") and "+" not in url.split("://",1)[0]:
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url

# Default: local SQLite (works with no setup). For online/multi-PC set DATABASE_URL to PostgreSQL.
DATABASE_URL = _normalize_db_url(os.getenv("DATABASE_URL", "sqlite:///./raypos_server.db"))
JWT_SECRET = os.getenv("JWT_SECRET", "raypos-dev-secret-change-in-production-2026")
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "480"))
API_HOST = os.getenv("API_HOST", "0.0.0.0")
# PORT is used by many online hosts (Render/Railway/Fly/Heroku-style)
API_PORT = int(os.getenv("PORT", os.getenv("API_PORT", "8000")))
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
SERVER_NODE_ID = os.getenv("SERVER_NODE_ID", "MAIN")
