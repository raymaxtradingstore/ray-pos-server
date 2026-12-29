"""RAY POS v1.0 — Central FastAPI server (PostgreSQL / SQLAlchemy / Alembic)."""
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from config import CORS_ORIGINS, DATABASE_URL, SERVER_NODE_ID
from database import db_dialect
from seed import seed
import auth, core, catalog, documents, sync


@asynccontextmanager
async def lifespan(app: FastAPI):
    seed()
    yield


app = FastAPI(title="RAY POS API", version="1.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])

for r in (auth.router, core.router, catalog.router, documents.router, sync.router):
    app.include_router(r)


@app.get("/")
def root():
    return {"service": "RAY POS Central Server", "version": "1.0.0",
            "database": "PostgreSQL" if "postgres" in DATABASE_URL else "SQLite (dev fallback)",
            "dialect": db_dialect(), "node": SERVER_NODE_ID,
            "docs": "/docs", "health": "/api/auth/health"}


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    return JSONResponse(status_code=500, content={"detail": f"Internal error: {exc}"})

try:
        seed()  # Vercel serverless: ensure tables/admin on cold start
except Exception:
        pass
