# ==============================================================================
# Chrono Chess Python Backend (FastAPI + SQLAlchemy + SQLite/MySQL/PostgreSQL)
# Production-Ready "Command Center" Version 10.0
# ==============================================================================

import asyncio
import hashlib
import hmac
import html
import importlib.util
import json
import logging
import math
import mimetypes
import os
import random
import re
import secrets
import struct
import time
import urllib.parse
import uuid
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

import httpx
import jwt
import uvicorn
from cryptography import x509
from dotenv import load_dotenv
from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import (
    Boolean,
    Column,
    Float,
    Integer,
    JSON,
    String,
    Text,
    and_,
    create_engine,
    or_,
    text,
)
from sqlalchemy.orm import Session, declarative_base, sessionmaker
from sqlalchemy.orm.attributes import flag_modified

load_dotenv()

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("chronochess")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("text/javascript", ".js")
START_TIME = time.time()

# ==========================================
# 1. CONFIGURATION (ENVIRONMENT-DRIVEN)
# ==========================================
APP_VERSION = "11.0"
APP_NAME = os.getenv("APP_NAME", "Chrono Chess").strip() or "Chrono Chess"
ENV = os.getenv("ENV", "development").strip().lower()
FIREBASE_PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID", "chrono-chess")
ALLOW_FREE_BETA = os.getenv("ALLOW_FREE_BETA", "false").lower() == "true"
MAX_CHAT_LOGS = int(os.getenv("MAX_CHAT_LOGS", "2000"))
MIN_AGE = int(os.getenv("MIN_AGE", "13"))
LOCATION_EXPIRY_MINUTES = int(os.getenv("LOCATION_EXPIRY_MINUTES", "60"))

# Stripe Billing Configuration (only verified webhooks may grant/revoke tiers)
STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "").strip()
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "").strip()
STRIPE_PRICE_PRO = os.getenv("STRIPE_PRICE_PRO", "").strip()
STRIPE_PRICE_ORGANIZER = os.getenv("STRIPE_PRICE_ORGANIZER", "").strip()
STRIPE_PRICE_THEME_NEON = os.getenv("STRIPE_PRICE_THEME_NEON", "").strip()
STRIPE_PRICE_THEME_CABIN = os.getenv("STRIPE_PRICE_THEME_CABIN", "").strip()
STRIPE_PRICE_THEME_ROYAL = os.getenv("STRIPE_PRICE_THEME_ROYAL", "").strip()
STRIPE_PRICE_THEME_OBSIDIAN = os.getenv("STRIPE_PRICE_THEME_OBSIDIAN", "").strip()
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")

# 3D Hangout Theme Shop Catalog (procedural Three.js materials + lighting + ambient audio)
HANGOUT_THEMES_CONFIG = {
    "classic_studio": {
        "id": "classic_studio",
        "name": "Classic Studio",
        "priceCents": 0,
        "priceLabel": "Free",
        "tagline": "Warm broadcast key lighting, alabaster & slate board, brushed brass rim.",
        "accent": "#facc15",
        "stripePriceEnv": "",
    },
    "midnight_neon_rooftop": {
        "id": "midnight_neon_rooftop",
        "name": "Midnight Neon Rooftop",
        "priceCents": 499,
        "priceLabel": "$4.99",
        "tagline": "Cyberpunk magenta/cyan skyline lights, glossy carbon board, distant city hum.",
        "accent": "#38bdf8",
        "stripePriceEnv": STRIPE_PRICE_THEME_NEON,
    },
    "cozy_rainy_cabin": {
        "id": "cozy_rainy_cabin",
        "name": "Cozy Rainy Cabin",
        "priceCents": 499,
        "priceLabel": "$4.99",
        "tagline": "Amber fireplace glow, warm cedar & walnut board, soft rain on glass.",
        "accent": "#fb923c",
        "stripePriceEnv": STRIPE_PRICE_THEME_CABIN,
    },
    "royal_gold_emerald": {
        "id": "royal_gold_emerald",
        "name": "Royal Gold & Emerald",
        "priceCents": 799,
        "priceLabel": "$7.99",
        "tagline": "Tournament emerald marble & champagne gold pieces, grand salon resonance.",
        "accent": "#10b981",
        "stripePriceEnv": STRIPE_PRICE_THEME_ROYAL,
    },
    "obsidian_void": {
        "id": "obsidian_void",
        "name": "Obsidian Void",
        "priceCents": 999,
        "priceLabel": "$9.99",
        "tagline": "Pitch-black monolithic obsidian board, violet rim light, ethereal synth drone.",
        "accent": "#a855f7",
        "stripePriceEnv": STRIPE_PRICE_THEME_OBSIDIAN,
    },
}

# Central single-source-of-truth tier definitions (only lists features currently built and working)
TIERS_CONFIG = {
    "free": {
        "id": "free",
        "name": "Free",
        "priceLabel": "$0",
        "features": [
            "3D online & AI chess play",
            "Free Ranked ELO & leaderboards",
            "Approximate-area Radar (~1 km privacy)",
            "Hide me from the map (always free)",
            "Real-time chat, Quick Chat & rematches",
            "Block & report safety tools",
        ],
    },
    "pro": {
        "id": "pro",
        "name": "Pro",
        "priceLabel": "$4.99/mo",
        "features": [
            "Everything in Free",
            "Pro supporter badge",
        ],
    },
    "organizer": {
        "id": "organizer",
        "name": "Organizer",
        "priceLabel": "$19.99/mo",
        "features": [
            "Everything in Pro",
            "Community organizer supporter tier",
        ],
    },
}

_DEFAULT_BLOCKED_WORDS = {
    "fuck", "fucking", "shit", "bitch", "asshole", "cunt", "bastard",
    "nigger", "nigga", "faggot", "fag", "retard", "kike", "spic", "chink", "whore", "slut",
}


def _get_blocked_words() -> set:
    extra = os.getenv("PROFANITY_WORDS", "")
    words = set(_DEFAULT_BLOCKED_WORDS)
    for w in extra.split(","):
        cleaned = w.strip().lower()
        if cleaned:
            words.add(cleaned)
    return words


def contains_prohibited_language(text_val: Optional[str]) -> bool:
    if not text_val:
        return False
    lowered = text_val.lower()
    tokens = re.findall(r"[a-z0-9]+", lowered)
    blocked = _get_blocked_words()
    return any(tok in blocked for tok in tokens)


def enforce_clean_text(text_val: Optional[str], field_name: str = "Message") -> None:
    if contains_prohibited_language(text_val):
        raise HTTPException(
            status_code=400,
            detail=f"{field_name} contains prohibited language. Please keep conversations respectful.",
        )


def normalize_database_url(url: str) -> str:
    """Normalize legacy postgres:// URLs to SQLAlchemy-compatible postgresql://."""
    u = (url or "").strip()
    if u.startswith("postgres://"):
        return u.replace("postgres://", "postgresql://", 1)
    if u.startswith("postgres+"):
        return "postgresql+" + u[len("postgres+"):]
    return u


def _resolve_postgres_driver_url(url: str) -> str:
    """Select an installed PostgreSQL DBAPI driver (psycopg v3 or psycopg2) cleanly."""
    normalized = normalize_database_url(url)
    has_psycopg = importlib.util.find_spec("psycopg") is not None
    has_psycopg2 = importlib.util.find_spec("psycopg2") is not None

    if normalized.startswith("postgresql+psycopg://"):
        if not has_psycopg and has_psycopg2:
            return normalized.replace("postgresql+psycopg://", "postgresql+psycopg2://", 1)
        return normalized
    if normalized.startswith("postgresql+psycopg2://"):
        if not has_psycopg2 and has_psycopg:
            return normalized.replace("postgresql+psycopg2://", "postgresql+psycopg://", 1)
        return normalized
    if normalized.startswith("postgresql://"):
        if has_psycopg:
            return normalized.replace("postgresql://", "postgresql+psycopg://", 1)
        if has_psycopg2:
            return normalized.replace("postgresql://", "postgresql+psycopg2://", 1)
    return normalized


def validate_production_env(
    env: str,
    secret_key: Optional[str],
    admin_pass: Optional[str],
    cors_origins: List[str],
    database_url: Optional[str] = None,
) -> None:
    """Fail fast in production if critical security or database environment variables are missing or unsafe."""
    if (env or "").strip().lower() != "production":
        return

    errors: List[str] = []
    if not (secret_key and secret_key.strip()):
        errors.append("SECRET_KEY must be set in production")
    if not (admin_pass and admin_pass.strip()):
        errors.append("ADMIN_PASS must be set in production")
    if not (database_url and database_url.strip()):
        errors.append("DATABASE_URL must be set in production")
    if not cors_origins or any(origin == "*" for origin in cors_origins):
        errors.append("CORS_ORIGINS must explicitly list allowed origins (wildcard '*' is forbidden in production)")

    if errors:
        raise RuntimeError("Invalid production configuration: " + "; ".join(errors))


CORS_ORIGINS_RAW = os.getenv("CORS_ORIGINS", "*")
CORS_ORIGINS = [o.strip() for o in CORS_ORIGINS_RAW.split(",") if o.strip()]

_RAW_SECRET_KEY = os.getenv("SECRET_KEY", "").strip()
_RAW_ADMIN_PASS = os.getenv("ADMIN_PASS", "").strip()
_RAW_DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

validate_production_env(ENV, _RAW_SECRET_KEY, _RAW_ADMIN_PASS, CORS_ORIGINS, _RAW_DATABASE_URL)


# Persistent local secret fallback for signing guest tokens when SECRET_KEY is unset (non-production only)
def _load_or_create_secret_key() -> str:
    if _RAW_SECRET_KEY:
        return _RAW_SECRET_KEY
    secret_file = BASE_DIR / ".secret_key"
    try:
        if secret_file.exists():
            val = secret_file.read_text(encoding="utf-8").strip()
            if val:
                return val
        val = secrets.token_urlsafe(48)
        secret_file.write_text(val, encoding="utf-8")
        return val
    except Exception:
        return secrets.token_urlsafe(48)


SECRET_KEY = _load_or_create_secret_key()

ADMIN_USERNAME = os.getenv("ADMIN_USER", "admin")
ADMIN_PASSWORD = _RAW_ADMIN_PASS
if not ADMIN_PASSWORD:
    ADMIN_PASSWORD = secrets.token_urlsafe(16)
    logger.warning(
        "ADMIN_PASS env var not set. Generated temporary admin password for this session: %s",
        ADMIN_PASSWORD,
    )
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "")

app = FastAPI(title=f"{APP_NAME} API", version=APP_VERSION)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False if "*" in CORS_ORIGINS else True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ==========================================
# 2. DATABASE SETUP & AUTO-FALLBACK
# ==========================================
def _create_db_engine():
    # Priority 1: Explicit DATABASE_URL (Required in ENV=production; PostgreSQL / MySQL / SQLite)
    database_url = _resolve_postgres_driver_url(os.getenv("DATABASE_URL", ""))
    if database_url:
        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        eng = create_engine(database_url, pool_pre_ping=True, connect_args=connect_args)
        with eng.connect():
            pass
        logger.info("Connected to database via DATABASE_URL (%s)", eng.dialect.driver)
        return eng

    # Priority 2: Explicit MySQL credentials via DB_HOST
    mysql_host = os.getenv("DB_HOST")
    if mysql_host:
        mysql_user = os.getenv("DB_USER", "root")
        mysql_password = os.getenv("DB_PASS", "")
        mysql_db = os.getenv("DB_NAME", "localchess_db")
        mysql_port = os.getenv("DB_PORT", "3306")

        safe_password = urllib.parse.quote_plus(mysql_password)
        auth_string = f"{mysql_user}:{safe_password}@" if mysql_password else f"{mysql_user}@"
        server_url = f"mysql+pymysql://{auth_string}{mysql_host}:{mysql_port}/"
        db_url = f"mysql+pymysql://{auth_string}{mysql_host}:{mysql_port}/{mysql_db}"

        try:
            server_engine = create_engine(server_url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
            with server_engine.connect() as conn:
                conn.execute(text(f"CREATE DATABASE IF NOT EXISTS `{mysql_db}`"))
            eng = create_engine(db_url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
            with eng.connect():
                pass
            logger.info("MySQL connected successfully (%s/%s)", mysql_host, mysql_db)
            return eng
        except Exception as exc:
            logger.warning("MySQL connection failed (%s). Falling back to SQLite.", exc)

    # Priority 3: Local SQLite (fast, zero-config default)
    sqlite_path = BASE_DIR / "localchess.db"
    logger.info("Using local SQLite database at %s", sqlite_path)
    return create_engine(
        f"sqlite:///{sqlite_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )


engine = _create_db_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def _now() -> float:
    return time.time()


# --- Database Models ---
class DBPlayer(Base):
    __tablename__ = "players"
    id = Column(String(255), primary_key=True, index=True)
    name = Column(String(255), default="Player")
    avatar = Column(String(500), default="")
    status = Column(String(500), default="Looking for a game!")
    about = Column(String(1000), default="")
    baseLocation = Column(String(255), default="Local Area")
    isOnline = Column(Boolean, default=False)
    lat = Column(Float, nullable=True)
    lng = Column(Float, nullable=True)
    wins = Column(Integer, default=0)
    losses = Column(Integer, default=0)
    elo = Column(Integer, default=1200)
    platform = Column(String(50), default="local")
    linkedUsername = Column(String(255), default="none")
    hasRanked = Column(Boolean, default=True)
    isPremium = Column(Boolean, default=False)
    tier = Column(String(50), default="free")
    stripeCustomerId = Column(String(255), nullable=True)
    stripeSubscriptionId = Column(String(255), nullable=True)
    isIncognito = Column(Boolean, default=False)
    isBot = Column(Boolean, default=False)
    isBanned = Column(Boolean, default=False)
    warnings = Column(Integer, default=0)
    ageConfirmed = Column(Boolean, default=False)
    ageConfirmedAt = Column(Float, nullable=True)
    locationUpdatedAt = Column(Float, nullable=True)
    friendCode = Column(String(16), nullable=True, index=True)
    unlockedThemes = Column(JSON, default=lambda: ["classic_studio"])
    activeTheme = Column(String(64), default="classic_studio")
    updatedAt = Column(Float, default=_now)


class DBMessage(Base):
    __tablename__ = "messages"
    id = Column(String(255), primary_key=True, index=True)
    senderId = Column(String(255), index=True)
    recipientId = Column(String(255), index=True)
    senderName = Column(String(255))
    recipientName = Column(String(255))
    senderAvatar = Column(String(500))
    recipientAvatar = Column(String(500))
    text = Column(String(1000))
    location = Column(String(500))
    time = Column(String(255))
    format = Column(String(255))
    status = Column(String(50), default="pending")
    read = Column(Boolean, default=False)
    chatLogs = Column(JSON, default=list)
    isHangout = Column(Boolean, default=False)
    hangoutCode = Column(String(32), nullable=True, index=True)
    roomTheme = Column(String(64), default="classic_studio")
    timestamp = Column(Float, default=_now)
    salt = Column(String(255), default=lambda: secrets.token_hex(16))


class DBMarketItem(Base):
    __tablename__ = "market_items"
    id = Column(String(255), primary_key=True, index=True)
    sellerId = Column(String(255), index=True)
    sellerName = Column(String(255))
    sellerAvatar = Column(String(500))
    title = Column(String(255))
    price = Column(Float)
    description = Column(String(1000))
    imageUrl = Column(Text, nullable=True)
    lat = Column(Float)
    lng = Column(Float)
    views = Column(Integer, default=0)
    interactions = Column(Integer, default=0)
    timestamp = Column(Float, default=_now)


class DBReport(Base):
    __tablename__ = "reports"
    id = Column(Integer, primary_key=True, autoincrement=True)
    reporterId = Column(String(255))
    reportedUserId = Column(String(255))
    reason = Column(String(255))
    details = Column(String(2000))
    status = Column(String(50), default="open")
    adminAction = Column(String(100), nullable=True)
    resolvedAt = Column(Float, nullable=True)
    timestamp = Column(Float, default=_now)


class DBBlock(Base):
    __tablename__ = "blocks"
    id = Column(Integer, primary_key=True, autoincrement=True)
    blockerId = Column(String(255), index=True)
    blockedId = Column(String(255), index=True)
    createdAt = Column(Float, default=_now)


class DBFriendship(Base):
    __tablename__ = "friendships"
    id = Column(Integer, primary_key=True, autoincrement=True)
    requester_id = Column(String(255), index=True, nullable=False)
    addressee_id = Column(String(255), index=True, nullable=False)
    status = Column(String(32), default="pending", nullable=False)  # pending | accepted | blocked
    created_at = Column(Float, default=_now)


# Create tables & run safe additive migrations
Base.metadata.create_all(bind=engine)


def _quote_ident(name: str) -> str:
    return f"`{name}`" if engine.dialect.name == "mysql" else f'"{name}"'


_BOOL_FALSE = "FALSE" if engine.dialect.name == "postgresql" else "0"

_COLUMN_MIGRATIONS = [
    ("players", "lat", "FLOAT"),
    ("players", "lng", "FLOAT"),
    ("players", "wins", "INTEGER DEFAULT 0"),
    ("players", "losses", "INTEGER DEFAULT 0"),
    ("players", "elo", "INTEGER DEFAULT 1200"),
    ("players", "platform", "VARCHAR(50)"),
    ("players", "linkedUsername", "VARCHAR(255)"),
    ("players", "updatedAt", "FLOAT"),
    ("players", "hasRanked", f"BOOLEAN DEFAULT {_BOOL_FALSE}"),
    ("players", "isPremium", f"BOOLEAN DEFAULT {_BOOL_FALSE}"),
    ("players", "tier", "VARCHAR(50) DEFAULT 'free'"),
    ("players", "stripeCustomerId", "VARCHAR(255)"),
    ("players", "stripeSubscriptionId", "VARCHAR(255)"),
    ("players", "isIncognito", f"BOOLEAN DEFAULT {_BOOL_FALSE}"),
    ("players", "isBot", f"BOOLEAN DEFAULT {_BOOL_FALSE}"),
    ("players", "isBanned", f"BOOLEAN DEFAULT {_BOOL_FALSE}"),
    ("players", "warnings", "INTEGER DEFAULT 0"),
    ("players", "ageConfirmed", f"BOOLEAN DEFAULT {_BOOL_FALSE}"),
    ("players", "ageConfirmedAt", "FLOAT"),
    ("players", "locationUpdatedAt", "FLOAT"),
    ("players", "friendCode", "VARCHAR(16)"),
    ("players", "unlockedThemes", "JSON"),
    ("players", "activeTheme", "VARCHAR(64) DEFAULT 'classic_studio'"),
    ("reports", "status", "VARCHAR(50) DEFAULT 'open'"),
    ("reports", "adminAction", "VARCHAR(100)"),
    ("reports", "resolvedAt", "FLOAT"),
    ("market_items", "imageUrl", "TEXT"),
    ("market_items", "views", "INTEGER DEFAULT 0"),
    ("market_items", "interactions", "INTEGER DEFAULT 0"),
    ("messages", "timestamp", "FLOAT"),
    ("messages", "chatLogs", "JSON"),
    ("messages", "read", f"BOOLEAN DEFAULT {_BOOL_FALSE}"),
    ("messages", "format", "VARCHAR(255)"),
    ("messages", "salt", "VARCHAR(255)"),
    ("messages", "isHangout", f"BOOLEAN DEFAULT {_BOOL_FALSE}"),
    ("messages", "hangoutCode", "VARCHAR(32)"),
    ("messages", "roomTheme", "VARCHAR(64) DEFAULT 'classic_studio'"),
    ("friendships", "requester_id", "VARCHAR(255)"),
    ("friendships", "addressee_id", "VARCHAR(255)"),
    ("friendships", "status", "VARCHAR(32) DEFAULT 'pending'"),
    ("friendships", "created_at", "FLOAT"),
]

for _table, _col, _col_def in _COLUMN_MIGRATIONS:
    # On PostgreSQL, repair any mixed-case columns that earlier unquoted ALTER TABLE statements folded to lowercase
    if engine.dialect.name == "postgresql" and _col != _col.lower():
        try:
            with engine.begin() as conn:
                existing = {
                    row[0]
                    for row in conn.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = 'public' AND table_name = :t"
                        ),
                        {"t": _table},
                    ).fetchall()
                }
                if _col not in existing and _col.lower() in existing:
                    conn.execute(
                        text(
                            f'ALTER TABLE "{_table}" RENAME COLUMN "{_col.lower()}" TO "{_col}"'
                        )
                    )
        except Exception:
            pass
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    f"ALTER TABLE {_quote_ident(_table)} ADD COLUMN {_quote_ident(_col)} {_col_def}"
                )
            )
    except Exception:
        pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ==========================================
# 3. AUTHENTICATION (FIREBASE RS256 + SIGNED GUEST HS256)
# ==========================================
_FIREBASE_CERTS_URL = (
    "https://www.googleapis.com/robot/v1/metadata/x509/"
    "securetoken@system.gserviceaccount.com"
)
_firebase_cert_cache: Dict[str, Any] = {"certs": {}, "expires_at": 0.0}


async def _get_firebase_certs(force_refresh: bool = False) -> Dict[str, str]:
    now = time.time()
    if not force_refresh and _firebase_cert_cache["certs"] and now < _firebase_cert_cache["expires_at"]:
        return _firebase_cert_cache["certs"]

    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.get(_FIREBASE_CERTS_URL)
        resp.raise_for_status()
        certs = resp.json()
        max_age = 3600
        cc = resp.headers.get("cache-control", "")
        for part in cc.split(","):
            part = part.strip()
            if part.startswith("max-age="):
                try:
                    max_age = max(60, int(part.split("=", 1)[1]))
                except ValueError:
                    pass
        _firebase_cert_cache["certs"] = certs
        _firebase_cert_cache["expires_at"] = now + max_age
        return certs


def create_guest_token(uid: str) -> str:
    now = int(time.time())
    payload = {
        "sub": uid,
        "uid": uid,
        "iss": "chronochess-guest",
        "iat": now,
        "exp": now + 60 * 60 * 24 * 30,  # 30 days
        "is_guest": True,
    }
    return jwt.encode(payload, SECRET_KEY, algorithm="HS256")


async def verify_auth_token(token: str) -> Dict[str, Any]:
    if not token:
        raise HTTPException(status_code=401, detail="Missing authentication token")

    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Malformed authentication token")

    alg = header.get("alg")

    # 1) Signed Local Guest Token (HS256)
    if alg == "HS256":
        try:
            payload = jwt.decode(
                token,
                SECRET_KEY,
                algorithms=["HS256"],
                issuer="chronochess-guest",
            )
            uid = payload.get("sub") or payload.get("uid")
            if not uid:
                raise HTTPException(status_code=401, detail="Invalid guest token payload")
            return {"uid": uid, "email": None, "is_guest": True}
        except jwt.PyJWTError:
            raise HTTPException(status_code=401, detail="Invalid or expired guest session")

    # 2) Firebase ID Token (RS256 verified against Google's public X.509 certs)
    if alg == "RS256":
        kid = header.get("kid")
        if not kid:
            raise HTTPException(status_code=401, detail="Missing key ID in Firebase token")

        try:
            certs = await _get_firebase_certs()
            cert_pem = certs.get(kid)
            if not cert_pem:
                certs = await _get_firebase_certs(force_refresh=True)
                cert_pem = certs.get(kid)
            if not cert_pem:
                raise HTTPException(status_code=401, detail="Unknown Firebase signing key")

            cert_obj = x509.load_pem_x509_certificate(cert_pem.encode("utf-8"))
            public_key = cert_obj.public_key()
            payload = jwt.decode(
                token,
                public_key,
                algorithms=["RS256"],
                audience=FIREBASE_PROJECT_ID,
                issuer=f"https://securetoken.google.com/{FIREBASE_PROJECT_ID}",
            )
            uid = payload.get("sub") or payload.get("user_id")
            if not uid:
                raise HTTPException(status_code=401, detail="Invalid Firebase token subject")
            return {
                "uid": uid,
                "email": payload.get("email"),
                "is_guest": payload.get("firebase", {}).get("sign_in_provider") == "anonymous",
            }
        except HTTPException:
            raise
        except httpx.HTTPError as exc:
            logger.error("Failed to fetch Firebase public keys: %s", exc)
            raise HTTPException(status_code=503, detail="Authentication verification unavailable")
        except jwt.PyJWTError as exc:
            raise HTTPException(status_code=401, detail=f"Invalid Firebase token: {exc}")

    raise HTTPException(status_code=401, detail="Unsupported token algorithm")


async def get_current_user(request: Request) -> Dict[str, Any]:
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authorization Bearer token required")
    token = auth_header.split(" ", 1)[1].strip()
    return await verify_auth_token(token)


async def get_optional_user(request: Request) -> Optional[Dict[str, Any]]:
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header.split(" ", 1)[1].strip()
    try:
        return await verify_auth_token(token)
    except HTTPException:
        return None


# ==========================================
# 4. ERROR LOGGING & VALIDATION HELPERS
# ==========================================
@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    safe_errors = jsonable_encoder(exc.errors())
    logger.warning("422 validation error on %s: %s", request.url.path, safe_errors)
    return JSONResponse(status_code=422, content={"detail": safe_errors})


_ALLOWED_DATA_IMAGE_RE = re.compile(
    r"^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=\s]+$"
)


def _sanitize_url(url: Optional[str]) -> str:
    if not url:
        return ""
    u = url.strip()
    if u.startswith(("https://", "http://")):
        return u[:500]
    return ""


def _validate_market_image_url(url: Optional[str]) -> str:
    if url is None or url == "":
        return ""
    u = url.strip()
    if u.startswith(("https://", "http://")):
        return u
    if _ALLOWED_DATA_IMAGE_RE.match(u):
        return u
    raise ValueError(
        "imageUrl must start with https://, http://, or data:image/(png|jpeg|webp);base64,"
    )


def _sanitize_market_image_url(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    try:
        return _validate_market_image_url(url)
    except ValueError:
        return None


def _model_to_dict(model: BaseModel, exclude_unset: bool = False) -> dict:
    if hasattr(model, "model_dump"):
        return model.model_dump(exclude_unset=exclude_unset)
    return model.dict(exclude_unset=exclude_unset)


# ==========================================
# 4B. IP-BASED RATE LIMITING
# ==========================================
class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int, window_seconds: int):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)

    def check(self, key: str) -> Tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        bucket = self._hits[key]
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_requests:
            retry_after = max(1, int(self.window_seconds - (now - bucket[0])) + 1)
            return False, retry_after
        bucket.append(now)
        return True, 0

    def reset(self) -> None:
        self._hits.clear()


guest_rate_limiter = SlidingWindowRateLimiter(
    max_requests=int(os.getenv("RATE_LIMIT_GUEST_MAX", "15")),
    window_seconds=int(os.getenv("RATE_LIMIT_GUEST_WINDOW", "60")),
)
report_rate_limiter = SlidingWindowRateLimiter(
    max_requests=int(os.getenv("RATE_LIMIT_REPORT_MAX", "10")),
    window_seconds=int(os.getenv("RATE_LIMIT_REPORT_WINDOW", "60")),
)
admin_rate_limiter = SlidingWindowRateLimiter(
    max_requests=int(os.getenv("RATE_LIMIT_ADMIN_MAX", "30")),
    window_seconds=int(os.getenv("RATE_LIMIT_ADMIN_WINDOW", "60")),
)


def _get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return first_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _enforce_rate_limit(limiter: SlidingWindowRateLimiter, request: Request) -> None:
    ip = _get_client_ip(request)
    allowed, retry_after = limiter.check(ip)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )


def rate_limit_guest(request: Request) -> None:
    _enforce_rate_limit(guest_rate_limiter, request)


def rate_limit_report(request: Request) -> None:
    _enforce_rate_limit(report_rate_limiter, request)


def rate_limit_admin(request: Request) -> None:
    _enforce_rate_limit(admin_rate_limiter, request)


# ==========================================
# 5. PYDANTIC MODELS
# ==========================================
class Coordinates(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0)
    lng: float = Field(..., ge=-180.0, le=180.0)


class PlayerUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=60)
    avatar: Optional[str] = Field(None, max_length=500)
    status: Optional[str] = Field(None, max_length=200)
    about: Optional[str] = Field(None, max_length=500)
    baseLocation: Optional[str] = Field(None, max_length=120)
    isOnline: Optional[bool] = None
    isIncognito: Optional[bool] = None
    coords: Optional[Coordinates] = None

    @field_validator("avatar")
    @classmethod
    def validate_avatar(cls, v: Optional[str]) -> Optional[str]:
        return _sanitize_url(v) if v is not None else v


class AdminPlayerUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=60)
    elo: Optional[int] = Field(None, ge=100, le=4000)
    wins: Optional[int] = Field(None, ge=0)
    losses: Optional[int] = Field(None, ge=0)
    status: Optional[str] = Field(None, max_length=200)
    isPremium: Optional[bool] = None
    hasRanked: Optional[bool] = None


class PlayerCreate(BaseModel):
    id: str = Field(..., min_length=1, max_length=255)
    name: Optional[str] = Field("Player", min_length=1, max_length=60)
    avatar: Optional[str] = Field("", max_length=500)
    status: Optional[str] = Field("Looking for a game!", max_length=200)
    about: Optional[str] = Field("", max_length=500)
    baseLocation: Optional[str] = Field("Local Area", max_length=120)
    coords: Optional[Coordinates] = None
    isOnline: Optional[bool] = False
    isIncognito: Optional[bool] = False
    ageConfirmed: bool = False

    @field_validator("avatar")
    @classmethod
    def validate_avatar(cls, v: Optional[str]) -> str:
        return _sanitize_url(v) if v else ""


class MarketItemCreate(BaseModel):
    sellerId: str
    sellerName: str = Field(..., max_length=60)
    sellerAvatar: str = Field("", max_length=500)
    title: str = Field(..., min_length=1, max_length=120)
    price: float = Field(..., ge=0.0, le=1000000.0)
    description: str = Field("", max_length=1000)
    imageUrl: str = Field("", max_length=2000000)
    coords: Coordinates

    @field_validator("imageUrl")
    @classmethod
    def validate_image_url(cls, v: str) -> str:
        return _validate_market_image_url(v)


class ChatLog(BaseModel):
    senderId: str
    text: str = Field(..., min_length=1, max_length=1000)
    audioBase64: Optional[str] = None
    timestamp: float = Field(default_factory=time.time)


class MatchMessageCreate(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    senderId: str
    recipientId: str
    senderName: str = Field(..., max_length=60)
    recipientName: str = Field(..., max_length=60)
    senderAvatar: str = Field("", max_length=500)
    recipientAvatar: str = Field("", max_length=500)
    text: str = Field("", max_length=500)
    location: str = Field("Arena Match", max_length=200)
    time: str = Field("Now", max_length=100)
    format: str = Field("10+0 Rapid", max_length=100)
    status: str = "pending"
    read: bool = False
    chatLogs: List[ChatLog] = []
    timestamp: float = Field(default_factory=_now)
    salt: str = Field(default_factory=lambda: secrets.token_hex(16))


class MessageUpdate(BaseModel):
    read: Optional[bool] = None
    status: Optional[str] = Field(None, pattern="^(pending|accepted|declined|completed|cancelled)$")
    winnerId: Optional[str] = None
    reason: Optional[str] = Field(None, max_length=100)


class ReportModel(BaseModel):
    reporterId: str
    reportedUserId: str
    reason: str = Field(..., min_length=1, max_length=255)
    details: str = Field("", max_length=2000)


class ReportActionRequest(BaseModel):
    action: str = Field(..., pattern="^(dismiss|warn|ban)$")


class BroadcastModel(BaseModel):
    message: str = Field(..., min_length=1, max_length=500)


class UpgradeRequest(BaseModel):
    tier: str = Field(..., pattern="^(pro|ranked|organizer)$")


class CheckoutRequest(BaseModel):
    tier: str = Field(..., pattern="^(pro|organizer)$")
    successUrl: Optional[str] = None
    cancelUrl: Optional[str] = None


# ==========================================
# 6. WEBSOCKET MANAGER (MULTI-TAB SAFE)
# ==========================================
class ConnectionManager:
    def __init__(self):
        self.active_connections: Dict[str, WebSocket] = {}

    async def connect(self, user_id: str, websocket: WebSocket):
        await websocket.accept()
        old = self.active_connections.get(user_id)
        self.active_connections[user_id] = websocket
        if old and old is not websocket:
            try:
                await old.close(code=1000, reason="Replaced by newer session")
            except Exception:
                pass

    def disconnect(self, user_id: str, websocket: Optional[WebSocket] = None) -> bool:
        """Returns True only if the active socket for user_id was removed."""
        current = self.active_connections.get(user_id)
        if current is None:
            return False
        if websocket is not None and current is not websocket:
            return False
        del self.active_connections[user_id]
        return True

    async def send_personal_message(self, message: dict, user_id: str):
        ws = self.active_connections.get(user_id)
        if ws:
            try:
                await ws.send_json(message)
            except Exception:
                pass

    async def broadcast_radar_update(self, player_data: dict, exclude_uids: Optional[set] = None):
        # Never leak incognito user presence or exact coordinates to other users
        if player_data.get("isIncognito") or player_data.get("isBanned"):
            payload = {"type": "RADAR_UPDATE", "data": {"id": player_data.get("id"), "isOnline": False, "coords": None}}
        else:
            payload = {"type": "RADAR_UPDATE", "data": player_data}
        blocked = exclude_uids or set()
        for uid, connection in list(self.active_connections.items()):
            if uid != player_data.get("id") and uid not in blocked:
                try:
                    await connection.send_json(payload)
                except Exception:
                    pass

    async def broadcast_announcement(self, text_msg: str):
        for _, connection in list(self.active_connections.items()):
            try:
                await connection.send_json({"type": "SERVER_ANNOUNCEMENT", "data": text_msg})
            except Exception:
                pass


manager = ConnectionManager()

# Atomic simultaneous matchmaking queue (prevents self-matching & duplicate pending races)
matchmaking_queue: Dict[str, Dict[str, Any]] = {}
matchmaking_lock = asyncio.Lock()
MATCHMAKING_TTL_SECONDS = 60.0

# Instant in-room rematch offers keyed by previous gameId -> {fromId, toId, expiresAt, ...}
rematch_offers: Dict[str, Dict[str, Any]] = {}
rematch_lock = asyncio.Lock()
REMATCH_OFFER_TTL_SECONDS = 10.0

# Waiting private Hangout rooms created via "Copy Hangout Link" (code -> {hostId, roomTheme, format, createdAt})
hangout_rooms: Dict[str, Dict[str, Any]] = {}
hangout_lock = asyncio.Lock()
HANGOUT_TTL_SECONDS = 3600.0


def _derive_friend_code(user_id: str) -> str:
    digest = hashlib.sha256(f"{SECRET_KEY}:fc:{user_id}".encode("utf-8")).hexdigest().upper()
    return f"CC-{digest[:6]}"


def _get_player_unlocked_themes(p: DBPlayer) -> List[str]:
    raw = getattr(p, "unlockedThemes", None)
    themes = list(raw) if isinstance(raw, list) else []
    if "classic_studio" not in themes:
        themes.insert(0, "classic_studio")
    if ALLOW_FREE_BETA:
        for tid in HANGOUT_THEMES_CONFIG.keys():
            if tid not in themes:
                themes.append(tid)
    return [t for t in themes if t in HANGOUT_THEMES_CONFIG]


def _get_player_active_theme(p: DBPlayer) -> str:
    unlocked = _get_player_unlocked_themes(p)
    active = getattr(p, "activeTheme", None) or "classic_studio"
    return active if active in unlocked else "classic_studio"


def _are_accepted_friends(db: Session, uid_a: str, uid_b: str) -> bool:
    if not uid_a or not uid_b or uid_a == uid_b:
        return False
    row = (
        db.query(DBFriendship)
        .filter(
            DBFriendship.status == "accepted",
            or_(
                and_(DBFriendship.requester_id == uid_a, DBFriendship.addressee_id == uid_b),
                and_(DBFriendship.requester_id == uid_b, DBFriendship.addressee_id == uid_a),
            ),
        )
        .first()
    )
    return row is not None


async def _dispatch_match_found(matched_msg: DBMessage, is_rematch: bool = False) -> dict:
    formatted = format_message(matched_msg)
    white_uid = matched_msg.senderId
    black_uid = matched_msg.recipientId
    is_hangout = bool(getattr(matched_msg, "isHangout", False))
    room_theme = getattr(matched_msg, "roomTheme", None) or "classic_studio"
    hangout_code = getattr(matched_msg, "hangoutCode", None)
    await manager.send_personal_message(
        {
            "type": "MATCH_FOUND",
            "messageId": matched_msg.id,
            "color": "w",
            "isRematch": is_rematch,
            "isHangout": is_hangout,
            "hangoutCode": hangout_code,
            "roomTheme": room_theme,
            "message": formatted,
        },
        white_uid,
    )
    await manager.send_personal_message(
        {
            "type": "MATCH_FOUND",
            "messageId": matched_msg.id,
            "color": "b",
            "isRematch": is_rematch,
            "isHangout": is_hangout,
            "hangoutCode": hangout_code,
            "roomTheme": room_theme,
            "message": formatted,
        },
        black_uid,
    )
    return formatted


def _create_accepted_match_row(
    db: Session,
    white_player: DBPlayer,
    black_player: DBPlayer,
    location: str = "Global Quick Match",
    fmt: str = "10+0 Rapid",
    text_msg: str = "Quick Match paired!",
    is_hangout: bool = False,
    hangout_code: Optional[str] = None,
    room_theme: Optional[str] = None,
) -> DBMessage:
    resolved_theme = room_theme if (room_theme in HANGOUT_THEMES_CONFIG) else _get_player_active_theme(white_player)
    new_match = DBMessage(
        id=str(uuid.uuid4()),
        senderId=white_player.id,
        recipientId=black_player.id,
        senderName=white_player.name or "Player",
        recipientName=black_player.name or "Player",
        senderAvatar=_sanitize_url(white_player.avatar),
        recipientAvatar=_sanitize_url(black_player.avatar),
        text=text_msg,
        location=location or "Global Quick Match",
        time="Now",
        format=fmt or "10+0 Rapid",
        status="accepted",
        read=True,
        chatLogs=[],
        isHangout=bool(is_hangout),
        hangoutCode=hangout_code,
        roomTheme=resolved_theme,
        timestamp=time.time(),
        salt=secrets.token_hex(16),
    )
    db.add(new_match)
    db.commit()
    db.refresh(new_match)
    return new_match


def _haversine_miles(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r_miles = 3958.8
    d_lat = math.radians(lat2 - lat1)
    d_lng = math.radians(lng2 - lng1)
    a = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2
    )
    return r_miles * 2 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def approximate_coords(user_id: str, lat: Optional[float], lng: Optional[float]) -> Optional[Dict[str, float]]:
    """Snap coordinates to a ~1 km grid plus a stable HMAC-derived per-user offset.
    Exact user coordinates are NEVER sent to any client, WebSocket, or admin view."""
    if lat is None or lng is None:
        return None
    # ~1 km grid step in degrees (~0.009 deg lat; scaled by cos(lat) for lng)
    lat_step = 0.009
    cos_lat = max(0.2, math.cos(math.radians(lat)))
    lng_step = 0.009 / cos_lat

    grid_lat = round(lat / lat_step) * lat_step
    grid_lng = round(lng / lng_step) * lng_step

    digest = hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"approx-loc:{user_id}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    u1, u2 = struct.unpack(">II", digest[:8])
    # Deterministic offset within [-0.45, +0.45] of one ~1km cell, avoiding zero offset
    f1 = (u1 / 0xFFFFFFFF) * 0.9 - 0.45
    f2 = (u2 / 0xFFFFFFFF) * 0.9 - 0.45
    if abs(f1) < 0.08:
        f1 = 0.12 if f1 >= 0 else -0.12
    if abs(f2) < 0.08:
        f2 = 0.12 if f2 >= 0 else -0.12

    approx_lat = max(-89.9, min(89.9, grid_lat + f1 * lat_step))
    approx_lng = max(-179.9, min(179.9, grid_lng + f2 * lng_step))
    # Guarantee approximated coordinates never equal the exact input coordinates
    if abs(approx_lat - lat) < 0.0005 and abs(approx_lng - lng) < 0.0005:
        approx_lat = max(-89.9, min(89.9, approx_lat + 0.0025))
        approx_lng = max(-179.9, min(179.9, approx_lng + 0.0025))
    return {"lat": round(approx_lat, 4), "lng": round(approx_lng, 4)}


def _get_blocked_peer_ids(db: Session, user_id: Optional[str]) -> set:
    if not user_id:
        return set()
    rows = (
        db.query(DBBlock)
        .filter(or_(DBBlock.blockerId == user_id, DBBlock.blockedId == user_id))
        .all()
    )
    peers = set()
    for r in rows:
        peers.add(r.blockedId if r.blockerId == user_id else r.blockerId)
    return peers


def _is_blocked_between(db: Session, uid_a: str, uid_b: str) -> bool:
    if not uid_a or not uid_b or uid_a == uid_b:
        return False
    found = (
        db.query(DBBlock)
        .filter(
            or_(
                and_(DBBlock.blockerId == uid_a, DBBlock.blockedId == uid_b),
                and_(DBBlock.blockerId == uid_b, DBBlock.blockedId == uid_a),
            )
        )
        .first()
    )
    return found is not None


def _purge_stale_locations(db: Session) -> None:
    """Clear stored coordinates and online status after LOCATION_EXPIRY_MINUTES of inactivity."""
    if LOCATION_EXPIRY_MINUTES <= 0:
        return
    cutoff = time.time() - (LOCATION_EXPIRY_MINUTES * 60)
    stale_players = (
        db.query(DBPlayer)
        .filter(
            or_(DBPlayer.lat.isnot(None), DBPlayer.lng.isnot(None)),
            DBPlayer.updatedAt < cutoff,
        )
        .all()
    )
    if stale_players:
        for p in stale_players:
            p.lat = None
            p.lng = None
            p.locationUpdatedAt = None
            if not getattr(p, "isBot", False):
                p.isOnline = False
        db.commit()


def _effective_tier(p: DBPlayer) -> str:
    stored = (getattr(p, "tier", None) or ("pro" if getattr(p, "isPremium", False) else "free")).lower()
    if stored in ("organizer", "pro"):
        return stored
    if ALLOW_FREE_BETA:
        return "pro"
    return "free"


def format_player(p: DBPlayer) -> dict:
    approx = approximate_coords(p.id, p.lat, p.lng) if p.isOnline and not getattr(p, "isIncognito", False) else None
    eff_tier = _effective_tier(p)
    return {
        "id": p.id,
        "name": p.name or "Player",
        "avatar": _sanitize_url(p.avatar)
        or f"https://api.dicebear.com/9.x/bottts-neutral/svg?seed={urllib.parse.quote(p.id)}&backgroundColor=eab308",
        "status": p.status or "Looking for a game!",
        "about": p.about or "",
        "baseLocation": p.baseLocation or "Local Area",
        "isOnline": bool(p.isOnline) and not bool(getattr(p, "isBanned", False)),
        "coords": approx,
        "wins": p.wins or 0,
        "losses": getattr(p, "losses", 0) or 0,
        "elo": p.elo if p.elo is not None else 1200,
        "platform": "bot" if getattr(p, "isBot", False) else (p.platform or "local"),
        "linkedUsername": p.linkedUsername or "none",
        "updatedAt": p.updatedAt or 0,
        "hasRanked": not bool(getattr(p, "isBot", False)),
        "tier": eff_tier,
        "isPremium": eff_tier in ("pro", "organizer"),
        "isOrganizer": eff_tier == "organizer",
        "isIncognito": bool(getattr(p, "isIncognito", False)),
        "isBot": bool(getattr(p, "isBot", False)),
        "isBanned": bool(getattr(p, "isBanned", False)),
        "warnings": getattr(p, "warnings", 0) or 0,
        "ageConfirmed": bool(getattr(p, "ageConfirmed", False)),
        "hasBillingCustomer": bool(getattr(p, "stripeCustomerId", None)),
        "friendCode": getattr(p, "friendCode", None) or _derive_friend_code(p.id),
        "unlockedThemes": _get_player_unlocked_themes(p),
        "activeTheme": _get_player_active_theme(p),
    }


def format_message(m: DBMessage) -> dict:
    return {
        "id": m.id,
        "senderId": m.senderId,
        "recipientId": m.recipientId,
        "senderName": m.senderName,
        "recipientName": m.recipientName,
        "senderAvatar": _sanitize_url(m.senderAvatar),
        "recipientAvatar": _sanitize_url(m.recipientAvatar),
        "text": m.text,
        "location": m.location,
        "time": m.time,
        "format": m.format,
        "status": m.status,
        "read": bool(m.read),
        "chatLogs": m.chatLogs or [],
        "isHangout": bool(getattr(m, "isHangout", False)),
        "hangoutCode": getattr(m, "hangoutCode", None),
        "roomTheme": getattr(m, "roomTheme", None) or "classic_studio",
        "timestamp": m.timestamp,
        "salt": m.salt,
    }


def format_market_item(i: DBMarketItem) -> dict:
    return {
        "id": i.id,
        "sellerId": i.sellerId,
        "sellerName": i.sellerName,
        "sellerAvatar": _sanitize_url(i.sellerAvatar),
        "title": i.title,
        "price": i.price,
        "description": i.description,
        "imageUrl": _sanitize_market_image_url(getattr(i, "imageUrl", None)),
        "views": getattr(i, "views", 0) or 0,
        "interactions": getattr(i, "interactions", 0) or 0,
        "coords": {"lat": i.lat, "lng": i.lng} if i.lat is not None and i.lng is not None else None,
        "timestamp": i.timestamp,
    }


# ==========================================
# 7. ADMIN PANEL SECURITY
# ==========================================
security_basic = HTTPBasic()


def verify_admin(credentials: HTTPBasicCredentials = Depends(security_basic)):
    correct_username = secrets.compare_digest(credentials.username, ADMIN_USERNAME)
    correct_password = secrets.compare_digest(credentials.password, ADMIN_PASSWORD)
    if not (correct_username and correct_password):
        raise HTTPException(
            status_code=401,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


# ==========================================
# 8. FRONTEND SERVING & HEALTH CHECK
# ==========================================
@app.get("/", include_in_schema=False)
async def serve_frontend():
    index_path = BASE_DIR / "index.html"
    if index_path.exists():
        return FileResponse(index_path, media_type="text/html")
    return JSONResponse({"status": "Chrono Chess API Active", "version": APP_VERSION})


@app.get("/static/{file_path:path}", include_in_schema=False)
async def serve_static_asset(file_path: str):
    if not STATIC_DIR.exists():
        raise HTTPException(status_code=404, detail="Static asset not found")
    static_root = STATIC_DIR.resolve()
    target = (static_root / file_path).resolve()
    try:
        target.relative_to(static_root)
    except ValueError:
        raise HTTPException(status_code=404, detail="Static asset not found")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Static asset not found")

    suffix = target.suffix.lower()
    if suffix == ".wasm":
        media_type = "application/wasm"
    elif suffix == ".js":
        media_type = "text/javascript"
    else:
        media_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"

    return FileResponse(
        target,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/api/config")
async def get_public_config():
    return {
        "appName": APP_NAME,
        "version": APP_VERSION,
        "env": ENV,
        "minAge": MIN_AGE,
        "allowFreeBeta": ALLOW_FREE_BETA,
        "locationExpiryMinutes": LOCATION_EXPIRY_MINUTES,
        "billingEnabled": bool(STRIPE_SECRET_KEY),
        "tiers": TIERS_CONFIG,
    }


def _render_legal_page(title: str, subtitle: str, body_html: str) -> HTMLResponse:
    safe_app = html.escape(APP_NAME)
    safe_title = html.escape(title)
    safe_sub = html.escape(subtitle)
    doc = f"""<!DOCTYPE html>
<html lang="en" class="dark">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{safe_title} - {safe_app}</title>
    <meta name="description" content="{safe_title} for {safe_app}">
    <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-neutral-950 text-neutral-200 font-sans antialiased min-h-screen flex flex-col">
    <header class="border-b border-neutral-800 bg-neutral-900/90 sticky top-0 z-20">
        <div class="max-w-3xl mx-auto px-4 py-4 flex items-center justify-between gap-4">
            <a href="/" class="font-black text-xl tracking-tight uppercase text-white">{safe_app}</a>
            <nav class="flex items-center gap-4 text-xs font-bold uppercase tracking-wider text-neutral-400">
                <a href="/terms" class="hover:text-yellow-400">Terms</a>
                <a href="/privacy" class="hover:text-yellow-400">Privacy</a>
                <a href="/safety" class="hover:text-yellow-400">Safety</a>
                <a href="/" class="bg-yellow-500 text-neutral-950 px-3 py-1.5 rounded-lg font-black hover:bg-yellow-400">Back to App</a>
            </nav>
        </div>
    </header>
    <main class="max-w-3xl mx-auto px-4 py-10 flex-1 w-full">
        <div class="mb-6 bg-yellow-500/10 border border-yellow-500/40 text-yellow-300 px-4 py-3 rounded-xl text-xs font-black uppercase tracking-wider">
            DRAFT – requires legal review before full commercial release
        </div>
        <h1 class="text-3xl sm:text-4xl font-black text-white mb-2">{safe_title}</h1>
        <p class="text-neutral-400 text-sm mb-8">{safe_sub}</p>
        <div class="space-y-6 text-sm leading-relaxed text-neutral-300">{body_html}</div>
    </main>
    <footer class="border-t border-neutral-800 py-6 text-center text-xs text-neutral-500">
        {safe_app} &middot; <a href="/terms" class="hover:text-white">Terms</a> &middot; <a href="/privacy" class="hover:text-white">Privacy</a> &middot; <a href="/safety" class="hover:text-white">Meetup Safety</a>
    </footer>
</body>
</html>"""
    return HTMLResponse(content=doc)


@app.get("/terms", response_class=HTMLResponse, include_in_schema=False)
async def terms_page():
    safe_app = html.escape(APP_NAME)
    body = f"""
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">1. Eligibility &amp; Age Requirement</h2>
            <p>You must be at least {MIN_AGE} years old (or the minimum digital consent age in your jurisdiction, such as 16 in parts of the EU) to create an account on {safe_app}.</p>
        </section>
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">2. Acceptable Conduct &amp; Fair Play</h2>
            <p>Players must treat others respectfully in chat and at in-person games. Harassment, hate speech, impersonation, engine cheating in rated games, and knowingly submitting false in-person match results are prohibited and may result in warnings or account bans.</p>
        </section>
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">3. In-Person Meetups</h2>
            <p>{safe_app} helps players discover nearby chess games, venues, and community events. {safe_app} does not supervise in-person meetups or vet participants. You are solely responsible for your personal safety when meeting anyone in person. Always meet in public venues and review our <a href="/safety" class="text-yellow-400 underline">Meetup Safety Guide</a>.</p>
        </section>
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">4. Subscriptions &amp; Billing</h2>
            <p>Core gameplay, ranked ratings, leaderboards, approximate-area radar, hiding from the map, blocking/reporting, and the in-person chess clock are free. Optional paid tiers (Pro and Organizer/Venue) are billed through Stripe and can be managed or cancelled via the Stripe Billing Portal.</p>
        </section>
    """
    return _render_legal_page("Terms of Service", f"DRAFT – requires legal review. Applies to your use of {APP_NAME}.", body)


@app.get("/privacy", response_class=HTMLResponse, include_in_schema=False)
async def privacy_page():
    safe_app = html.escape(APP_NAME)
    body = f"""
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">1. Approximate Location Privacy</h2>
            <p>Location sharing on {safe_app} is strictly opt-in. When you share your location to appear on the local radar, your coordinates are snapped to an approximate ~1 km area grid with a private per-user offset before any other user or map sees them. We <strong>never</strong> transmit your exact GPS coordinates to other players. Your stored coordinates are automatically cleared whenever you go offline or after {LOCATION_EXPIRY_MINUTES} minutes of inactivity. You can also toggle &ldquo;Hide me from the map&rdquo; at any time for free.</p>
        </section>
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">2. Account, Chat &amp; Match Data</h2>
            <p>We store your display name, rating history, match logs, messages, and optional linked chess platform usernames so the service works across devices. Chat messages are automatically screened for abusive language and may be reviewed by moderators if a user submits a report.</p>
        </section>
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">3. Payments &amp; Third Parties</h2>
            <p>Paid subscriptions are processed by Stripe; {safe_app} never stores your credit card number. Authentication uses Firebase Auth or signed guest tokens. Map tiles are loaded from OpenStreetMap.</p>
        </section>
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">4. Your Controls</h2>
            <p>You can go offline, hide yourself from the map, block any user, or report abuse directly in the app. To request account or data deletion, contact the site administrator.</p>
        </section>
    """
    return _render_legal_page("Privacy Policy", f"DRAFT – requires legal review. How {APP_NAME} handles location, chat, and account data.", body)


@app.get("/safety", response_class=HTMLResponse, include_in_schema=False)
async def safety_page():
    safe_app = html.escape(APP_NAME)
    body = f"""
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">1. Always Meet in Public Places</h2>
            <p>Choose busy, well-lit public venues such as cafés, libraries, chess clubs, campus student centers, or public parks. Never agree to meet at a private residence or isolated spot with someone you do not already know.</p>
        </section>
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">2. Tell a Friend &amp; Stay in Control</h2>
            <p>Let a friend or family member know where you are playing and when you expect to be back. Arrange your own transportation and keep your phone charged.</p>
        </section>
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">3. Cancel or Leave Any Time</h2>
            <p>If anything feels uncomfortable before or during a meetup, you can cancel immediately in the app or leave the venue. Your safety always comes before a chess game.</p>
        </section>
        <section class="bg-neutral-900 border border-neutral-800 rounded-2xl p-6">
            <h2 class="text-lg font-black text-white mb-2">4. Block &amp; Report Tools</h2>
            <p>Use the <strong>Block</strong> button on any player&rsquo;s profile to immediately hide them from your radar, leaderboards, chat, and matchmaking. Use <strong>Report</strong> on profiles or in chat to alert {safe_app} moderators about harassment, no-shows, or suspicious behaviour.</p>
        </section>
    """
    return _render_legal_page("In-Person Meetup Safety Guide", f"DRAFT – requires legal review. Practical guidelines for playing over-the-board chess with {APP_NAME}.", body)


@app.get("/api/health")
def health_check(db: Session = Depends(get_db)):
    db_ok = True
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "version": APP_VERSION,
        "database": "connected" if db_ok else "error",
        "active_connections": len(manager.active_connections),
        "uptime_seconds": round(time.time() - START_TIME, 1),
    }


# ==========================================
# 9. AUTH & PUBLIC REST API ENDPOINTS
# ==========================================
@app.post("/api/auth/guest")
async def create_guest_session(_: None = Depends(rate_limit_guest)):
    """Issues a signed guest JWT so players can join even without Firebase Anonymous Auth."""
    uid = f"guest_{uuid.uuid4().hex[:16]}"
    token = create_guest_token(uid)
    return {"uid": uid, "token": token, "isGuest": True}


@app.get("/api/admin/check")
async def check_admin_status(user: dict = Depends(get_current_user)):
    is_admin = bool(
        ADMIN_EMAIL and user.get("email") and user["email"].lower() == ADMIN_EMAIL.lower()
    )
    return {"isAdmin": is_admin}


@app.get("/api/players/{user_id}")
async def get_player(
    user_id: str,
    db: Session = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_user),
):
    _purge_stale_locations(db)
    db_player = db.query(DBPlayer).filter(DBPlayer.id == user_id).first()
    if not db_player:
        raise HTTPException(status_code=404, detail="Player not found")
    if getattr(db_player, "isBanned", False) and (not current_user or current_user["uid"] != user_id):
        raise HTTPException(status_code=404, detail="Player not found")
    if current_user and current_user["uid"] != user_id and _is_blocked_between(db, current_user["uid"], user_id):
        raise HTTPException(status_code=404, detail="Player not found")
    # Hide incognito status/coords from other users
    data = format_player(db_player)
    if data["isIncognito"] and (not current_user or current_user["uid"] != user_id):
        data["isOnline"] = False
        data["coords"] = None
    return data


@app.post("/api/players")
async def create_or_update_player(
    player: PlayerCreate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if player.id != current_user["uid"]:
        raise HTTPException(status_code=403, detail="Cannot create or modify another player's profile")

    enforce_clean_text(player.name, "Display name")
    enforce_clean_text(player.status, "Status")
    enforce_clean_text(player.about, "About")

    try:
        db_player = db.query(DBPlayer).filter(DBPlayer.id == player.id).first()
        if db_player and getattr(db_player, "isBanned", False):
            raise HTTPException(status_code=403, detail="This account has been banned")

        if not db_player:
            if not player.ageConfirmed:
                raise HTTPException(
                    status_code=400,
                    detail=f"You must confirm you are at least {MIN_AGE} years old to create an account.",
                )
            db_player = DBPlayer(
                id=player.id,
                elo=1200,
                wins=0,
                losses=0,
                platform="local",
                linkedUsername="none",
                hasRanked=True,
                isPremium=False,
                isIncognito=False,
                isBot=False,
                isBanned=False,
                warnings=0,
                ageConfirmed=True,
                ageConfirmedAt=time.time(),
                friendCode=_derive_friend_code(player.id),
                unlockedThemes=["classic_studio"],
                activeTheme="classic_studio",
            )
            db.add(db_player)
        elif player.ageConfirmed and not getattr(db_player, "ageConfirmed", False):
            db_player.ageConfirmed = True
            db_player.ageConfirmedAt = time.time()

        if not getattr(db_player, "friendCode", None):
            db_player.friendCode = _derive_friend_code(player.id)
        if not getattr(db_player, "unlockedThemes", None):
            db_player.unlockedThemes = ["classic_studio"]
            flag_modified(db_player, "unlockedThemes")
        if not getattr(db_player, "activeTheme", None):
            db_player.activeTheme = "classic_studio"

        db_player.name = (player.name or "Player").strip()
        db_player.avatar = player.avatar or db_player.avatar or (
            f"https://api.dicebear.com/9.x/bottts-neutral/svg?seed={urllib.parse.quote(player.id)}&backgroundColor=eab308"
        )
        db_player.status = (player.status or "Looking for a game!").strip()
        db_player.about = (player.about or "").strip()
        db_player.baseLocation = (player.baseLocation or "Local Area").strip()
        db_player.isOnline = bool(player.isOnline)
        db_player.isIncognito = bool(player.isIncognito)
        now = time.time()
        db_player.updatedAt = now

        if not db_player.isOnline:
            db_player.lat = None
            db_player.lng = None
            db_player.locationUpdatedAt = None
        elif player.coords:
            db_player.lat = player.coords.lat
            db_player.lng = player.coords.lng
            db_player.locationUpdatedAt = now

        db.commit()
        db.refresh(db_player)
        formatted = format_player(db_player)
        blocked_peers = _get_blocked_peer_ids(db, db_player.id)
        await manager.broadcast_radar_update(formatted, exclude_uids=blocked_peers)
        return {"status": "success", "player": formatted}
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("Error saving player %s", player.id)
        raise HTTPException(status_code=500, detail=f"Database save error: {exc}")


@app.patch("/api/players/{user_id}")
async def patch_player(
    user_id: str,
    updates: PlayerUpdate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if user_id != current_user["uid"]:
        raise HTTPException(status_code=403, detail="Cannot modify another player's profile")

    db_player = db.query(DBPlayer).filter(DBPlayer.id == user_id).first()
    if not db_player:
        raise HTTPException(status_code=404, detail="Player not found")
    if getattr(db_player, "isBanned", False):
        raise HTTPException(status_code=403, detail="This account has been banned")

    update_data = _model_to_dict(updates, exclude_unset=True)
    if "name" in update_data:
        enforce_clean_text(update_data["name"], "Display name")
    if "status" in update_data:
        enforce_clean_text(update_data["status"], "Status")
    if "about" in update_data:
        enforce_clean_text(update_data["about"], "About")

    # Hide-from-map (isIncognito) is FREE for all players
    now = time.time()
    for key, value in update_data.items():
        if key == "coords" and value is not None:
            db_player.lat = value["lat"]
            db_player.lng = value["lng"]
            db_player.locationUpdatedAt = now
        elif hasattr(db_player, key):
            setattr(db_player, key, value)

    # Clear stored coordinates whenever a user goes offline
    if update_data.get("isOnline") is False:
        db_player.lat = None
        db_player.lng = None
        db_player.locationUpdatedAt = None

    db_player.updatedAt = now
    try:
        db.commit()
        db.refresh(db_player)
        formatted = format_player(db_player)

        if any(k in update_data for k in ("coords", "isOnline", "isIncognito", "name", "status")):
            blocked_peers = _get_blocked_peer_ids(db, user_id)
            await manager.broadcast_radar_update(formatted, exclude_uids=blocked_peers)

        return {"status": "success", "player": formatted}
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Database save error: {exc}")


@app.post("/api/players/{user_id}/upgrade")
async def upgrade_player_tier(
    user_id: str,
    req: UpgradeRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if user_id != current_user["uid"]:
        raise HTTPException(status_code=403, detail="Cannot upgrade another player's account")

    db_player = db.query(DBPlayer).filter(DBPlayer.id == user_id).first()
    if not db_player:
        raise HTTPException(status_code=404, detail="Player not found")

    # Ranked play is always free for everyone
    if req.tier == "ranked":
        db_player.hasRanked = True
        db.commit()
        db.refresh(db_player)
        return {"status": "success", "player": format_player(db_player)}

    # Paid tiers may ONLY be changed via a verified Stripe webhook (unless ALLOW_FREE_BETA=true)
    if not ALLOW_FREE_BETA:
        raise HTTPException(
            status_code=402,
            detail="Subscriptions are managed via Stripe Checkout (/api/billing/checkout).",
        )

    db_player.tier = req.tier
    db_player.isPremium = True
    db_player.hasRanked = True
    db_player.updatedAt = time.time()
    db.commit()
    db.refresh(db_player)
    formatted = format_player(db_player)
    await manager.broadcast_radar_update(formatted)
    return {"status": "success", "player": formatted}


# --- STRIPE BILLING ENDPOINTS (ONLY VERIFIED WEBHOOK GRANTS/REVOKES TIERS) ---
def _verify_stripe_signature(payload_bytes: bytes, sig_header: str, secret: str, tolerance_sec: int = 300) -> bool:
    if not sig_header or not secret:
        return False
    timestamp = None
    signatures = []
    for part in sig_header.split(","):
        part = part.strip()
        if part.startswith("t="):
            timestamp = part[2:]
        elif part.startswith("v1="):
            signatures.append(part[3:])
    if not timestamp or not signatures:
        return False
    try:
        ts_int = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts_int) > tolerance_sec:
        return False
    signed_payload = f"{timestamp}.".encode("utf-8") + payload_bytes
    expected = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in signatures)


def _tier_from_stripe_price(price_id: Optional[str]) -> Optional[str]:
    if not price_id:
        return None
    if STRIPE_PRICE_ORGANIZER and price_id == STRIPE_PRICE_ORGANIZER:
        return "organizer"
    if STRIPE_PRICE_PRO and price_id == STRIPE_PRICE_PRO:
        return "pro"
    return None


@app.post("/api/billing/checkout")
async def create_billing_checkout(
    req: CheckoutRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if ALLOW_FREE_BETA and req.tier == "pro":
        return {"mode": "free_beta", "message": "Free beta is active — all Pro features are already unlocked."}

    if not STRIPE_SECRET_KEY:
        raise HTTPException(status_code=503, detail="Stripe billing is not configured on this server yet.")

    price_id = STRIPE_PRICE_PRO if req.tier == "pro" else STRIPE_PRICE_ORGANIZER
    if not price_id:
        raise HTTPException(status_code=503, detail=f"Stripe price ID for tier '{req.tier}' is not configured.")

    base_url = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    success_url = req.successUrl if (req.successUrl and req.successUrl.startswith(base_url)) else f"{base_url}/?billing=success"
    cancel_url = req.cancelUrl if (req.cancelUrl and req.cancelUrl.startswith(base_url)) else f"{base_url}/?billing=cancelled"

    uid = current_user["uid"]
    player = db.query(DBPlayer).filter(DBPlayer.id == uid).first()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")

    form_data = {
        "mode": "subscription",
        "line_items[0][price]": price_id,
        "line_items[0][quantity]": "1",
        "success_url": success_url,
        "cancel_url": cancel_url,
        "client_reference_id": uid,
        "metadata[user_id]": uid,
        "metadata[tier]": req.tier,
    }
    if getattr(player, "stripeCustomerId", None):
        form_data["customer"] = player.stripeCustomerId

    async with httpx.AsyncClient(timeout=10.0) as client_http:
        resp = await client_http.post(
            "https://api.stripe.com/v1/checkout/sessions",
            auth=(STRIPE_SECRET_KEY, ""),
            data=form_data,
        )
    if resp.status_code >= 400:
        logger.error("Stripe checkout error: %s", resp.text)
        raise HTTPException(status_code=502, detail="Could not create Stripe checkout session.")
    data = resp.json()
    return {"mode": "stripe", "url": data.get("url"), "sessionId": data.get("id")}


@app.post("/api/billing/webhook")
async def stripe_billing_webhook(request: Request, db: Session = Depends(get_db)):
    if not STRIPE_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="Stripe webhook secret is not configured.")
    raw_body = await request.body()
    sig_header = request.headers.get("Stripe-Signature", "")
    if not _verify_stripe_signature(raw_body, sig_header, STRIPE_WEBHOOK_SECRET):
        raise HTTPException(status_code=400, detail="Invalid Stripe webhook signature")

    try:
        event = json.loads(raw_body.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid webhook JSON payload")

    event_type = event.get("type", "")
    obj = (event.get("data") or {}).get("object") or {}

    if event_type == "checkout.session.completed":
        metadata = obj.get("metadata") or {}
        uid = metadata.get("user_id") or obj.get("client_reference_id")
        purchase_type = metadata.get("purchase_type") or "tier"
        if uid:
            player = db.query(DBPlayer).filter(DBPlayer.id == uid).first()
            if player:
                if obj.get("customer"):
                    player.stripeCustomerId = str(obj["customer"])
                if purchase_type == "theme":
                    theme_id = str(metadata.get("theme_id") or "").strip()
                    if theme_id in HANGOUT_THEMES_CONFIG:
                        unlocked = _get_player_unlocked_themes(player)
                        if theme_id not in unlocked:
                            unlocked.append(theme_id)
                        player.unlockedThemes = unlocked
                        flag_modified(player, "unlockedThemes")
                        player.activeTheme = theme_id
                        player.updatedAt = time.time()
                        db.commit()
                        await manager.send_personal_message(
                            {
                                "type": "THEME_UNLOCKED",
                                "themeId": theme_id,
                                "unlockedThemes": unlocked,
                                "activeTheme": theme_id,
                            },
                            uid,
                        )
                else:
                    tier = metadata.get("tier") or "pro"
                    if tier not in ("pro", "organizer"):
                        tier = "pro"
                    player.tier = tier
                    player.isPremium = True
                    if obj.get("subscription"):
                        player.stripeSubscriptionId = str(obj["subscription"])
                    player.updatedAt = time.time()
                    db.commit()
                    await manager.broadcast_radar_update(format_player(player))

    elif event_type in ("customer.subscription.deleted", "customer.subscription.updated"):
        customer_id = obj.get("customer")
        sub_id = obj.get("id")
        sub_status = obj.get("status", "")
        player = None
        if sub_id:
            player = db.query(DBPlayer).filter(DBPlayer.stripeSubscriptionId == str(sub_id)).first()
        if not player and customer_id:
            player = db.query(DBPlayer).filter(DBPlayer.stripeCustomerId == str(customer_id)).first()

        if player:
            if event_type == "customer.subscription.deleted" or sub_status in ("canceled", "unpaid", "incomplete_expired"):
                player.tier = "free"
                player.isPremium = False
            elif sub_status in ("active", "trialing"):
                items = ((obj.get("items") or {}).get("data")) or []
                price_id = ((items[0].get("price") or {}).get("id")) if items else None
                mapped = _tier_from_stripe_price(price_id)
                if mapped:
                    player.tier = mapped
                player.isPremium = player.tier in ("pro", "organizer")
            player.updatedAt = time.time()
            db.commit()
            await manager.broadcast_radar_update(format_player(player))

    return {"received": True, "event": event_type}


@app.post("/api/billing/portal")
async def create_billing_portal(
    request: Request,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if not STRIPE_SECRET_KEY:
        raise HTTPException(status_code=503, detail="Stripe billing is not configured on this server yet.")
    player = db.query(DBPlayer).filter(DBPlayer.id == current_user["uid"]).first()
    if not player or not getattr(player, "stripeCustomerId", None):
        raise HTTPException(status_code=400, detail="No active Stripe billing account found.")

    base_url = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    async with httpx.AsyncClient(timeout=10.0) as client_http:
        resp = await client_http.post(
            "https://api.stripe.com/v1/billing_portal/sessions",
            auth=(STRIPE_SECRET_KEY, ""),
            data={"customer": player.stripeCustomerId, "return_url": f"{base_url}/"},
        )
    if resp.status_code >= 400:
        raise HTTPException(status_code=502, detail="Could not create Stripe billing portal session.")
    return {"url": resp.json().get("url")}


# ==========================================
# 9B. FRIENDS, PRIVATE HANGOUT ROOMS & 3D THEME SHOP
# ==========================================
class FriendRequestBody(BaseModel):
    friendCode: Optional[str] = Field(default=None, max_length=32)
    targetUserId: Optional[str] = Field(default=None, max_length=255)


class FriendRespondBody(BaseModel):
    action: str = Field(..., max_length=32)  # accept | decline | block


class HangoutCreateBody(BaseModel):
    friendId: Optional[str] = Field(default=None, max_length=255)
    format: Optional[str] = Field(default="10+0 Hangout", max_length=100)


class ShopThemeRequest(BaseModel):
    themeId: str = Field(..., max_length=64)
    successUrl: Optional[str] = Field(default=None, max_length=500)
    cancelUrl: Optional[str] = Field(default=None, max_length=500)


def _format_friend_summary(p: DBPlayer) -> dict:
    return {
        "id": p.id,
        "name": p.name or "Player",
        "avatar": _sanitize_url(p.avatar)
        or f"https://api.dicebear.com/9.x/bottts-neutral/svg?seed={urllib.parse.quote(p.id)}&backgroundColor=eab308",
        "elo": p.elo if p.elo is not None else 1200,
        "isOnline": bool(p.isOnline) and not bool(getattr(p, "isBanned", False)),
        "friendCode": getattr(p, "friendCode", None) or _derive_friend_code(p.id),
        "activeTheme": _get_player_active_theme(p),
    }


@app.get("/api/friends")
async def list_friends(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    uid = current_user["uid"]
    me = db.query(DBPlayer).filter(DBPlayer.id == uid).first()
    if not me:
        raise HTTPException(status_code=404, detail="Player not found")
    if not getattr(me, "friendCode", None):
        me.friendCode = _derive_friend_code(uid)
        db.commit()

    blocked_peers = _get_blocked_peer_ids(db, uid)
    rows = (
        db.query(DBFriendship)
        .filter(
            DBFriendship.status.in_(["pending", "accepted"]),
            or_(DBFriendship.requester_id == uid, DBFriendship.addressee_id == uid),
        )
        .order_by(DBFriendship.created_at.desc())
        .all()
    )

    peer_ids = list({r.addressee_id if r.requester_id == uid else r.requester_id for r in rows})
    peers_by_id: Dict[str, DBPlayer] = {}
    if peer_ids:
        for p in db.query(DBPlayer).filter(DBPlayer.id.in_(peer_ids)).all():
            peers_by_id[p.id] = p

    friends = []
    incoming = []
    outgoing = []
    for r in rows:
        peer_id = r.addressee_id if r.requester_id == uid else r.requester_id
        if peer_id in blocked_peers:
            continue
        peer = peers_by_id.get(peer_id)
        if not peer or getattr(peer, "isBanned", False):
            continue
        summary = _format_friend_summary(peer)
        summary["friendshipId"] = r.id
        summary["createdAt"] = r.created_at
        if r.status == "accepted":
            friends.append(summary)
        elif r.addressee_id == uid:
            incoming.append(summary)
        else:
            outgoing.append(summary)

    # Sort online friends first, then alphabetically
    friends.sort(key=lambda f: (not f["isOnline"], (f["name"] or "").lower()))
    return {
        "friendCode": me.friendCode,
        "friends": friends,
        "incomingRequests": incoming,
        "outgoingRequests": outgoing,
    }


@app.post("/api/friends/request")
async def send_friend_request(
    req: FriendRequestBody,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    uid = current_user["uid"]
    me = db.query(DBPlayer).filter(DBPlayer.id == uid).first()
    if not me:
        raise HTTPException(status_code=404, detail="Player profile not found")
    if getattr(me, "isBanned", False):
        raise HTTPException(status_code=403, detail="Account banned")

    target = None
    if req.targetUserId:
        target = db.query(DBPlayer).filter(DBPlayer.id == req.targetUserId.strip()).first()
    elif req.friendCode:
        code = req.friendCode.strip().upper()
        if not code.startswith("CC-") and len(code) == 6:
            code = f"CC-{code}"
        target = db.query(DBPlayer).filter(DBPlayer.friendCode == code).first()
        if not target:
            # Backfill scan for legacy players created before friendCode column existed
            for candidate in db.query(DBPlayer).filter(DBPlayer.friendCode.is_(None)).limit(500).all():
                derived = _derive_friend_code(candidate.id)
                candidate.friendCode = derived
                if derived == code:
                    target = candidate
            db.commit()
    else:
        raise HTTPException(status_code=400, detail="Provide a friendCode or targetUserId")

    if not target or getattr(target, "isBanned", False) or getattr(target, "isBot", False):
        raise HTTPException(status_code=404, detail="No player found with that Friend Code")
    if target.id == uid:
        raise HTTPException(status_code=400, detail="You cannot add yourself as a friend")
    if target.id in _get_blocked_peer_ids(db, uid):
        raise HTTPException(status_code=403, detail="Cannot send a friend request to this player")

    existing = (
        db.query(DBFriendship)
        .filter(
            or_(
                and_(DBFriendship.requester_id == uid, DBFriendship.addressee_id == target.id),
                and_(DBFriendship.requester_id == target.id, DBFriendship.addressee_id == uid),
            )
        )
        .first()
    )
    if existing:
        if existing.status == "blocked":
            raise HTTPException(status_code=403, detail="Cannot send a friend request to this player")
        if existing.status == "accepted":
            return {"status": "accepted", "friendshipId": existing.id, "friend": _format_friend_summary(target)}
        if existing.requester_id == target.id and existing.status == "pending":
            existing.status = "accepted"
            db.commit()
            await manager.send_personal_message(
                {"type": "FRIEND_UPDATE", "action": "accepted", "fromName": me.name or "Player"},
                target.id,
            )
            return {"status": "accepted", "friendshipId": existing.id, "friend": _format_friend_summary(target)}
        return {"status": "pending", "friendshipId": existing.id, "friend": _format_friend_summary(target)}

    row = DBFriendship(
        requester_id=uid,
        addressee_id=target.id,
        status="pending",
        created_at=time.time(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    await manager.send_personal_message(
        {
            "type": "FRIEND_REQUEST",
            "friendshipId": row.id,
            "fromId": uid,
            "fromName": me.name or "Player",
        },
        target.id,
    )
    return {"status": "pending", "friendshipId": row.id, "friend": _format_friend_summary(target)}


@app.post("/api/friends/{friendship_id}/respond")
async def respond_friend_request(
    friendship_id: int,
    body: FriendRespondBody,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    uid = current_user["uid"]
    action = body.action.strip().lower()
    if action not in ("accept", "decline", "block"):
        raise HTTPException(status_code=400, detail="Action must be accept, decline, or block")

    row = db.query(DBFriendship).filter(DBFriendship.id == friendship_id).first()
    if not row:
        raise HTTPException(status_code=404, detail="Friend request not found")
    if row.addressee_id != uid and row.requester_id != uid:
        raise HTTPException(status_code=403, detail="Not a participant in this friendship")

    other_id = row.requester_id if row.addressee_id == uid else row.addressee_id
    me = db.query(DBPlayer).filter(DBPlayer.id == uid).first()

    if action == "accept":
        if row.addressee_id != uid:
            raise HTTPException(status_code=403, detail="Only the recipient can accept a friend request")
        row.status = "accepted"
        db.commit()
        await manager.send_personal_message(
            {"type": "FRIEND_UPDATE", "action": "accepted", "fromName": (me.name if me else "Player")},
            other_id,
        )
        return {"status": "accepted", "friendshipId": row.id}

    if action == "block":
        row.status = "blocked"
        exists_blk = (
            db.query(DBBlock)
            .filter(DBBlock.blockerId == uid, DBBlock.blockedId == other_id)
            .first()
        )
        if not exists_blk:
            db.add(DBBlock(blockerId=uid, blockedId=other_id, createdAt=time.time()))
        db.commit()
        return {"status": "blocked", "friendshipId": row.id}

    # decline
    db.delete(row)
    db.commit()
    await manager.send_personal_message(
        {"type": "FRIEND_UPDATE", "action": "declined", "fromName": (me.name if me else "Player")},
        other_id,
    )
    return {"status": "declined"}


@app.delete("/api/friends/{friend_user_id}")
async def remove_friend(
    friend_user_id: str,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    uid = current_user["uid"]
    row = (
        db.query(DBFriendship)
        .filter(
            or_(
                and_(DBFriendship.requester_id == uid, DBFriendship.addressee_id == friend_user_id),
                and_(DBFriendship.requester_id == friend_user_id, DBFriendship.addressee_id == uid),
            )
        )
        .first()
    )
    if row:
        db.delete(row)
        db.commit()
    return {"status": "removed"}


@app.post("/api/hangout/create")
async def create_hangout_room(
    body: HangoutCreateBody,
    request: Request,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    uid = current_user["uid"]
    host = db.query(DBPlayer).filter(DBPlayer.id == uid).first()
    if not host:
        raise HTTPException(status_code=404, detail="Player not found")
    if getattr(host, "isBanned", False):
        raise HTTPException(status_code=403, detail="Account banned")

    now = time.time()
    host.isOnline = True
    host.updatedAt = now
    db.commit()

    room_theme = _get_player_active_theme(host)
    code = secrets.token_hex(4).upper()
    base_url = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")

    # Direct one-click "Invite to Table" with an accepted friend
    if body.friendId:
        friend_id = body.friendId.strip()
        if friend_id == uid:
            raise HTTPException(status_code=400, detail="Cannot invite yourself")
        if friend_id in _get_blocked_peer_ids(db, uid):
            raise HTTPException(status_code=403, detail="Cannot invite this player")
        if not _are_accepted_friends(db, uid, friend_id):
            raise HTTPException(status_code=403, detail="You can only invite accepted friends directly")
        friend = db.query(DBPlayer).filter(DBPlayer.id == friend_id).first()
        if not friend or getattr(friend, "isBanned", False):
            raise HTTPException(status_code=404, detail="Friend not found")

        matched_msg = _create_accepted_match_row(
            db,
            white_player=host,
            black_player=friend,
            location="Private Hangout Table",
            fmt=body.format or "10+0 Hangout",
            text_msg=f"{host.name or 'Friend'} invited you to a Private 3D Hangout!",
            is_hangout=True,
            hangout_code=code,
            room_theme=room_theme,
        )
        formatted = await _dispatch_match_found(matched_msg, is_rematch=False)
        return {
            "status": "started",
            "messageId": matched_msg.id,
            "color": "w",
            "hangoutCode": code,
            "roomTheme": room_theme,
            "url": f"{base_url}/?hangout={code}",
            "message": formatted,
        }

    # Shareable one-click Hangout Link ("Copy Hangout Link")
    async with hangout_lock:
        stale_codes = [
            c for c, info in hangout_rooms.items() if (now - float(info.get("createdAt", 0))) > HANGOUT_TTL_SECONDS
        ]
        for c in stale_codes:
            hangout_rooms.pop(c, None)
        hangout_rooms[code] = {
            "code": code,
            "hostId": uid,
            "hostName": host.name or "Player",
            "roomTheme": room_theme,
            "format": body.format or "10+0 Hangout",
            "createdAt": now,
        }

    return {
        "status": "waiting",
        "code": code,
        "roomTheme": room_theme,
        "url": f"{base_url}/?hangout={code}",
    }


@app.post("/api/hangout/join/{code}")
async def join_hangout_room(
    code: str,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    uid = current_user["uid"]
    norm_code = code.strip().upper()
    guest = db.query(DBPlayer).filter(DBPlayer.id == uid).first()
    if not guest:
        raise HTTPException(status_code=404, detail="Player not found")
    if getattr(guest, "isBanned", False):
        raise HTTPException(status_code=403, detail="Account banned")

    now = time.time()
    async with hangout_lock:
        room = hangout_rooms.get(norm_code)
        if not room or (now - float(room.get("createdAt", 0))) > HANGOUT_TTL_SECONDS:
            hangout_rooms.pop(norm_code, None)
            raise HTTPException(status_code=404, detail="Hangout link not found or expired")
        if room["hostId"] == uid:
            return {
                "status": "waiting",
                "code": norm_code,
                "roomTheme": room.get("roomTheme", "classic_studio"),
                "message": "Share this link with a friend—you're hosting this table!",
            }
        host_id = room["hostId"]
        room_fmt = room.get("format") or "10+0 Hangout"
        room_theme_snapshot = room.get("roomTheme") or "classic_studio"
        hangout_rooms.pop(norm_code, None)

    if host_id in _get_blocked_peer_ids(db, uid):
        raise HTTPException(status_code=403, detail="Unable to join this hangout room")

    host = db.query(DBPlayer).filter(DBPlayer.id == host_id).first()
    if not host or getattr(host, "isBanned", False):
        raise HTTPException(status_code=404, detail="Hangout host is no longer available")

    # Use the host's latest equipped theme when guest joins
    room_theme = _get_player_active_theme(host) or room_theme_snapshot
    matched_msg = _create_accepted_match_row(
        db,
        white_player=host,
        black_player=guest,
        location="Private Hangout Table",
        fmt=room_fmt,
        text_msg=f"Joined {host.name or 'Host'}'s Private 3D Hangout!",
        is_hangout=True,
        hangout_code=norm_code,
        room_theme=room_theme,
    )
    formatted = await _dispatch_match_found(matched_msg, is_rematch=False)
    return {
        "status": "matched",
        "messageId": matched_msg.id,
        "color": "b",
        "isHangout": True,
        "hangoutCode": norm_code,
        "roomTheme": room_theme,
        "message": formatted,
    }


@app.get("/api/shop/themes")
async def get_shop_themes(
    db: Session = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_user),
):
    unlocked = ["classic_studio"]
    active_theme = "classic_studio"
    if current_user:
        player = db.query(DBPlayer).filter(DBPlayer.id == current_user["uid"]).first()
        if player:
            unlocked = _get_player_unlocked_themes(player)
            active_theme = _get_player_active_theme(player)
    elif ALLOW_FREE_BETA:
        unlocked = list(HANGOUT_THEMES_CONFIG.keys())

    items = []
    for tid, cfg in HANGOUT_THEMES_CONFIG.items():
        items.append(
            {
                "id": cfg["id"],
                "name": cfg["name"],
                "priceCents": cfg["priceCents"],
                "priceLabel": cfg["priceLabel"],
                "tagline": cfg["tagline"],
                "accent": cfg["accent"],
                "unlocked": tid in unlocked,
                "active": tid == active_theme,
            }
        )
    return {
        "themes": items,
        "unlockedThemes": unlocked,
        "activeTheme": active_theme,
        "billingEnabled": bool(STRIPE_SECRET_KEY),
    }


@app.post("/api/shop/equip")
async def equip_shop_theme(
    req: ShopThemeRequest,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    theme_id = req.themeId.strip()
    if theme_id not in HANGOUT_THEMES_CONFIG:
        raise HTTPException(status_code=404, detail="Theme not found")
    uid = current_user["uid"]
    player = db.query(DBPlayer).filter(DBPlayer.id == uid).first()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")

    unlocked = _get_player_unlocked_themes(player)
    if theme_id not in unlocked:
        raise HTTPException(status_code=402, detail="Unlock this 3D Hangout Theme in the Shop first")

    player.activeTheme = theme_id
    player.updatedAt = time.time()

    # Sync host's newly equipped theme to any waiting hangout rooms and active hosted matches
    async with hangout_lock:
        for info in hangout_rooms.values():
            if info.get("hostId") == uid:
                info["roomTheme"] = theme_id

    active_hosted = (
        db.query(DBMessage)
        .filter(DBMessage.senderId == uid, DBMessage.status == "accepted")
        .order_by(DBMessage.timestamp.desc())
        .limit(5)
        .all()
    )
    sync_targets: List[Tuple[str, str]] = []
    for m in active_hosted:
        m.roomTheme = theme_id
        sync_targets.append((m.recipientId, m.id))

    db.commit()

    for guest_uid, gid in sync_targets:
        await manager.send_personal_message(
            {
                "type": "ROOM_THEME_UPDATE",
                "gameId": gid,
                "themeId": theme_id,
                "hostName": player.name or "Host",
            },
            guest_uid,
        )

    return {"status": "equipped", "activeTheme": theme_id, "unlockedThemes": unlocked}


@app.post("/api/shop/checkout")
async def create_shop_checkout(
    req: ShopThemeRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    theme_id = req.themeId.strip()
    theme_cfg = HANGOUT_THEMES_CONFIG.get(theme_id)
    if not theme_cfg:
        raise HTTPException(status_code=404, detail="Theme not found")

    uid = current_user["uid"]
    player = db.query(DBPlayer).filter(DBPlayer.id == uid).first()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")

    unlocked = _get_player_unlocked_themes(player)
    if theme_id in unlocked or theme_cfg["priceCents"] == 0 or ALLOW_FREE_BETA:
        if theme_id not in unlocked:
            unlocked.append(theme_id)
            player.unlockedThemes = unlocked
            flag_modified(player, "unlockedThemes")
        player.activeTheme = theme_id
        db.commit()
        return {
            "mode": "unlocked",
            "themeId": theme_id,
            "unlockedThemes": unlocked,
            "activeTheme": theme_id,
        }

    if not STRIPE_SECRET_KEY:
        raise HTTPException(
            status_code=503,
            detail="Stripe Shop checkout is not configured on this server yet. Use Preview Live to test themes!",
        )

    base_url = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    success_url = (
        req.successUrl
        if (req.successUrl and req.successUrl.startswith(base_url))
        else f"{base_url}/?shop=success&theme={urllib.parse.quote(theme_id)}"
    )
    cancel_url = (
        req.cancelUrl
        if (req.cancelUrl and req.cancelUrl.startswith(base_url))
        else f"{base_url}/?shop=cancelled"
    )

    form_data = {
        "mode": "payment",
        "success_url": success_url,
        "cancel_url": cancel_url,
        "client_reference_id": uid,
        "metadata[purchase_type]": "theme",
        "metadata[theme_id]": theme_id,
        "metadata[user_id]": uid,
    }
    if theme_cfg.get("stripePriceEnv"):
        form_data["line_items[0][price]"] = theme_cfg["stripePriceEnv"]
        form_data["line_items[0][quantity]"] = "1"
    else:
        form_data["line_items[0][price_data][currency]"] = "usd"
        form_data["line_items[0][price_data][unit_amount]"] = str(theme_cfg["priceCents"])
        form_data["line_items[0][price_data][product_data][name]"] = f"{APP_NAME} 3D Theme: {theme_cfg['name']}"
        form_data["line_items[0][price_data][product_data][description]"] = theme_cfg["tagline"]
        form_data["line_items[0][quantity]"] = "1"

    if getattr(player, "stripeCustomerId", None):
        form_data["customer"] = player.stripeCustomerId

    async with httpx.AsyncClient(timeout=10.0) as client_http:
        resp = await client_http.post(
            "https://api.stripe.com/v1/checkout/sessions",
            auth=(STRIPE_SECRET_KEY, ""),
            data=form_data,
        )
    if resp.status_code >= 400:
        logger.error("Stripe shop checkout error: %s", resp.text)
        raise HTTPException(status_code=502, detail="Could not create Stripe checkout session.")
    data = resp.json()
    return {"mode": "stripe", "url": data.get("url"), "sessionId": data.get("id")}


@app.get("/api/players")
async def get_active_players(
    db: Session = Depends(get_db),
    current_user: Optional[dict] = Depends(get_optional_user),
):
    _purge_stale_locations(db)
    players = db.query(DBPlayer).order_by(DBPlayer.updatedAt.desc()).limit(500).all()
    caller_uid = current_user["uid"] if current_user else None
    blocked_peers = _get_blocked_peer_ids(db, caller_uid)
    result = []
    for p in players:
        if getattr(p, "isBanned", False) and p.id != caller_uid:
            continue
        if p.id in blocked_peers:
            continue
        # Strictly hide hidden-from-map users from other players on the server side
        if getattr(p, "isIncognito", False) and p.id != caller_uid:
            continue
        result.append(format_player(p))
    return result


# --- BLOCKS ENDPOINTS ---
@app.get("/api/blocks")
async def list_blocked_users(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    rows = (
        db.query(DBBlock)
        .filter(DBBlock.blockerId == current_user["uid"])
        .order_by(DBBlock.createdAt.desc())
        .all()
    )
    blocked_ids = [r.blockedId for r in rows]
    players_by_id = {}
    if blocked_ids:
        for p in db.query(DBPlayer).filter(DBPlayer.id.in_(blocked_ids)).all():
            players_by_id[p.id] = p
    return [
        {
            "userId": r.blockedId,
            "name": players_by_id[r.blockedId].name if r.blockedId in players_by_id else r.blockedId,
            "avatar": format_player(players_by_id[r.blockedId])["avatar"] if r.blockedId in players_by_id else "",
            "createdAt": r.createdAt,
        }
        for r in rows
    ]


@app.post("/api/blocks/{user_id}")
async def block_user(
    user_id: str,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    blocker_id = current_user["uid"]
    if user_id == blocker_id:
        raise HTTPException(status_code=400, detail="Cannot block yourself")

    existing = (
        db.query(DBBlock)
        .filter(DBBlock.blockerId == blocker_id, DBBlock.blockedId == user_id)
        .first()
    )
    if not existing:
        db.add(DBBlock(blockerId=blocker_id, blockedId=user_id, createdAt=time.time()))

    # Cancel any pending challenges between them
    pending_msgs = (
        db.query(DBMessage)
        .filter(
            DBMessage.status == "pending",
            or_(
                and_(DBMessage.senderId == blocker_id, DBMessage.recipientId == user_id),
                and_(DBMessage.senderId == user_id, DBMessage.recipientId == blocker_id),
            ),
        )
        .all()
    )
    for m in pending_msgs:
        m.status = "cancelled"

    db.commit()
    return {"status": "blocked", "userId": user_id}


@app.delete("/api/blocks/{user_id}")
async def unblock_user(
    user_id: str,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    blocker_id = current_user["uid"]
    db.query(DBBlock).filter(
        DBBlock.blockerId == blocker_id,
        DBBlock.blockedId == user_id,
    ).delete()
    db.commit()
    return {"status": "unblocked", "userId": user_id}


# --- MARKETPLACE ENDPOINTS ---
@app.post("/api/market")
async def create_market_item(
    item: MarketItemCreate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if item.sellerId != current_user["uid"]:
        raise HTTPException(status_code=403, detail="Unauthorized seller ID")
    try:
        db_item = DBMarketItem(
            id=str(uuid.uuid4()),
            sellerId=item.sellerId,
            sellerName=item.sellerName,
            sellerAvatar=_sanitize_url(item.sellerAvatar),
            title=item.title,
            price=item.price,
            description=item.description,
            imageUrl=item.imageUrl,
            lat=item.coords.lat,
            lng=item.coords.lng,
            timestamp=time.time(),
        )
        db.add(db_item)
        db.commit()
        db.refresh(db_item)
        return {"status": "success", "item": format_market_item(db_item)}
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Database save error: {exc}")


@app.get("/api/market")
async def get_market_items(db: Session = Depends(get_db)):
    items = db.query(DBMarketItem).order_by(DBMarketItem.timestamp.desc()).limit(100).all()
    return [format_market_item(i) for i in items]


@app.get("/api/market/seller/{seller_id}")
async def get_seller_items(seller_id: str, db: Session = Depends(get_db)):
    items = (
        db.query(DBMarketItem)
        .filter(DBMarketItem.sellerId == seller_id)
        .order_by(DBMarketItem.timestamp.desc())
        .all()
    )
    return [format_market_item(i) for i in items]


@app.post("/api/market/{item_id}/view")
async def increment_market_view(item_id: str, db: Session = Depends(get_db)):
    item = db.query(DBMarketItem).filter(DBMarketItem.id == item_id).first()
    if item:
        item.views = (getattr(item, "views", 0) or 0) + 1
        db.commit()
    return {"status": "success"}


@app.delete("/api/market/{item_id}")
async def delete_market_item(
    item_id: str,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    item = db.query(DBMarketItem).filter(DBMarketItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Item not found.")
    if item.sellerId != current_user["uid"]:
        raise HTTPException(status_code=403, detail="Unauthorized")
    db.delete(item)
    db.commit()
    return {"status": "success"}


# --- MATCHMAKING QUEUE ENDPOINTS ---
@app.post("/api/matchmaking/join")
async def join_matchmaking(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    uid = current_user["uid"]
    db_player = db.query(DBPlayer).filter(DBPlayer.id == uid).first()
    if not db_player:
        raise HTTPException(status_code=404, detail="Player profile not found")
    if getattr(db_player, "isBanned", False):
        raise HTTPException(status_code=403, detail="This account has been banned")

    # Auto-mark searching player online regardless of Radar GO button or GPS permissions
    now = time.time()
    was_online = bool(db_player.isOnline)
    db_player.isOnline = True
    db_player.updatedAt = now
    db.commit()
    db.refresh(db_player)
    if not was_online:
        await manager.broadcast_radar_update(format_player(db_player), exclude_uids=_get_blocked_peer_ids(db, uid))

    if getattr(db_player, "isIncognito", False):
        raise HTTPException(status_code=400, detail="Disable 'Hide me from the map' to join Quick Match")

    blocked_peers = _get_blocked_peer_ids(db, uid)
    matched_msg = None
    matched_opp_id = None

    async with matchmaking_lock:
        # Prune stale queue entries
        stale_uids = [
            q_uid
            for q_uid, entry in matchmaking_queue.items()
            if (now - float(entry.get("joinedAt", 0))) > MATCHMAKING_TTL_SECONDS
        ]
        for q_uid in stale_uids:
            matchmaking_queue.pop(q_uid, None)

        # Find best waiting opponent (strictly excluding same uid, blocked peers, banned, bots, and hidden players)
        # Prefers local GPS proximity when available, and automatically expands globally to any waiting player
        candidates: List[Tuple[float, float, DBPlayer]] = []
        for cand_uid, entry in list(matchmaking_queue.items()):
            if cand_uid == uid or cand_uid in blocked_peers:
                continue
            cand_player = db.query(DBPlayer).filter(DBPlayer.id == cand_uid).first()
            if (
                not cand_player
                or getattr(cand_player, "isIncognito", False)
                or getattr(cand_player, "isBanned", False)
                or getattr(cand_player, "isBot", False)
            ):
                matchmaking_queue.pop(cand_uid, None)
                continue
            if (
                db_player.lat is not None
                and db_player.lng is not None
                and cand_player.lat is not None
                and cand_player.lng is not None
            ):
                dist = _haversine_miles(db_player.lat, db_player.lng, cand_player.lat, cand_player.lng)
            else:
                dist = 999999.0
            candidates.append((dist, float(entry.get("joinedAt", now)), cand_player))

        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1]))
            opp_player = candidates[0][2]
            matched_opp_id = opp_player.id
            matchmaking_queue.pop(opp_player.id, None)
            matchmaking_queue.pop(uid, None)

            # Reuse/promote an existing active challenge between them or create a fresh accepted match
            existing_active = (
                db.query(DBMessage)
                .filter(
                    DBMessage.status.in_(["pending", "accepted"]),
                    or_(
                        and_(DBMessage.senderId == opp_player.id, DBMessage.recipientId == uid),
                        and_(DBMessage.senderId == uid, DBMessage.recipientId == opp_player.id),
                    ),
                )
                .order_by(DBMessage.timestamp.desc())
                .first()
            )
            if existing_active and existing_active.status == "accepted":
                matched_msg = existing_active
            elif existing_active and existing_active.status == "pending":
                existing_active.status = "accepted"
                existing_active.read = True
                existing_active.chatLogs = []
                existing_active.timestamp = now
                flag_modified(existing_active, "chatLogs")
                db.commit()
                db.refresh(existing_active)
                matched_msg = existing_active
            else:
                matched_msg = _create_accepted_match_row(
                    db,
                    white_player=opp_player,
                    black_player=db_player,
                    location="Global Quick Match",
                    fmt="10+0 Rapid",
                    text_msg="Quick Match paired!",
                )
        else:
            matchmaking_queue[uid] = {
                "uid": uid,
                "joinedAt": now,
                "lat": db_player.lat,
                "lng": db_player.lng,
            }

    if matched_msg and matched_opp_id:
        formatted = await _dispatch_match_found(matched_msg, is_rematch=False)
        white_uid = matched_msg.senderId
        my_color = "w" if uid == white_uid else "b"
        return {
            "status": "matched",
            "messageId": matched_msg.id,
            "color": my_color,
            "message": formatted,
        }

    return {"status": "searching", "queueSize": len(matchmaking_queue)}


@app.post("/api/matchmaking/leave")
async def leave_matchmaking(current_user: dict = Depends(get_current_user)):
    async with matchmaking_lock:
        matchmaking_queue.pop(current_user["uid"], None)
    return {"status": "left"}


# --- CHAT / MATCH ENDPOINTS ---
@app.post("/api/messages")
async def create_match_request(
    msg: MatchMessageCreate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if msg.senderId != current_user["uid"]:
        raise HTTPException(status_code=403, detail="Sender ID must match authenticated user")
    if msg.senderId == msg.recipientId:
        raise HTTPException(status_code=400, detail="Cannot challenge yourself")
    if _is_blocked_between(db, msg.senderId, msg.recipientId):
        raise HTTPException(status_code=403, detail="Cannot challenge a blocked user")

    sender_player = db.query(DBPlayer).filter(DBPlayer.id == msg.senderId).first()
    if sender_player and getattr(sender_player, "isBanned", False):
        raise HTTPException(status_code=403, detail="This account has been banned")

    enforce_clean_text(msg.text, "Challenge message")
    enforce_clean_text(msg.location, "Location")

    # Only block if an ACTIVE (pending or accepted) match already exists between these two players.
    # Previous completed, declined, or cancelled matches never block a rematch or new challenge.
    active_match = (
        db.query(DBMessage)
        .filter(
            DBMessage.status.in_(["pending", "accepted"]),
            or_(
                and_(DBMessage.senderId == msg.senderId, DBMessage.recipientId == msg.recipientId),
                and_(DBMessage.senderId == msg.recipientId, DBMessage.recipientId == msg.senderId),
            ),
        )
        .first()
    )
    if active_match:
        raise HTTPException(
            status_code=409,
            detail="An active challenge or match already exists with this player.",
        )

    payload = _model_to_dict(msg)
    # Always force a brand-new unique match ID, fresh timestamp, and clean chatLogs for every match/rematch
    payload["id"] = str(uuid.uuid4())
    payload["status"] = "pending"
    payload["read"] = False
    payload["chatLogs"] = []
    payload["timestamp"] = time.time()
    payload["salt"] = secrets.token_hex(16)
    payload["senderAvatar"] = _sanitize_url(payload.get("senderAvatar"))
    payload["recipientAvatar"] = _sanitize_url(payload.get("recipientAvatar"))

    db_msg = DBMessage(**payload)
    db.add(db_msg)
    db.commit()
    db.refresh(db_msg)
    formatted = format_message(db_msg)
    await manager.send_personal_message(
        {"type": "NEW_MATCH_REQUEST", "data": formatted},
        msg.recipientId,
    )
    return {"status": "success", "messageId": db_msg.id, "message": formatted}


@app.get("/api/messages/{user_id}")
async def get_user_messages(
    user_id: str,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    if user_id != current_user["uid"]:
        raise HTTPException(status_code=403, detail="Cannot access another user's inbox")
    msgs = (
        db.query(DBMessage)
        .filter(or_(DBMessage.recipientId == user_id, DBMessage.senderId == user_id))
        .order_by(DBMessage.timestamp.desc())
        .limit(100)
        .all()
    )
    return [format_message(m) for m in msgs]


@app.post("/api/messages/{msg_id}/chat")
async def send_chat_log(
    msg_id: str,
    chat: ChatLog,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    db_msg = db.query(DBMessage).filter(DBMessage.id == msg_id).first()
    if not db_msg:
        raise HTTPException(status_code=404, detail="Match not found")

    if current_user["uid"] not in (db_msg.senderId, db_msg.recipientId):
        raise HTTPException(status_code=403, detail="Not a participant in this match")
    if _is_blocked_between(db, db_msg.senderId, db_msg.recipientId):
        raise HTTPException(status_code=403, detail="Cannot message a blocked user")

    if db_msg.status in ("declined", "completed", "cancelled"):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot send messages or moves on a {db_msg.status} match",
        )

    if not chat.text.startswith(("MOVE:", "FEN:")):
        raw_chat_text = chat.text[6:] if chat.text.startswith("QUICK:") else chat.text
        enforce_clean_text(raw_chat_text, "Message")

    current_logs = list(db_msg.chatLogs or [])
    if len(current_logs) >= MAX_CHAT_LOGS:
        raise HTTPException(
            status_code=400,
            detail=f"Match chat log limit ({MAX_CHAT_LOGS}) reached",
        )

    chat_dict = _model_to_dict(chat)
    chat_dict["senderId"] = current_user["uid"]
    chat_dict["timestamp"] = time.time()

    current_logs.append(chat_dict)
    db_msg.chatLogs = current_logs
    flag_modified(db_msg, "chatLogs")
    db.commit()

    target_id = db_msg.recipientId if current_user["uid"] == db_msg.senderId else db_msg.senderId
    await manager.send_personal_message(
        {"type": "CHAT_UPDATE", "messageId": msg_id, "chat": chat_dict},
        target_id,
    )
    return {"status": "success"}


@app.patch("/api/messages/{msg_id}")
async def update_message(
    msg_id: str,
    updates: MessageUpdate,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    db_msg = db.query(DBMessage).filter(DBMessage.id == msg_id).first()
    if not db_msg:
        raise HTTPException(status_code=404, detail="Match not found")

    if current_user["uid"] not in (db_msg.senderId, db_msg.recipientId):
        raise HTTPException(status_code=403, detail="Not a participant in this match")

    already_completed = db_msg.status == "completed"

    if updates.read is not None:
        db_msg.read = updates.read

    if updates.status is not None:
        # Only recipient can accept/decline a pending challenge
        if updates.status in ("accepted", "declined") and db_msg.status == "pending":
            if current_user["uid"] != db_msg.recipientId:
                raise HTTPException(status_code=403, detail="Only the challenged player can accept or decline")
        if not already_completed:
            db_msg.status = updates.status

    elo_delta = None
    if updates.status == "completed" and not already_completed:
        current_logs = list(db_msg.chatLogs or [])
        reason_text = updates.reason or "Match concluded"

        if updates.winnerId is not None:
            if updates.winnerId not in (db_msg.senderId, db_msg.recipientId):
                raise HTTPException(status_code=400, detail="Winner must be a match participant")

            winner = db.query(DBPlayer).filter(DBPlayer.id == updates.winnerId).first()
            loser_id = db_msg.senderId if db_msg.recipientId == updates.winnerId else db_msg.recipientId
            loser = db.query(DBPlayer).filter(DBPlayer.id == loser_id).first()

            if winner and loser:
                winner.wins = (winner.wins or 0) + 1
                loser.losses = (loser.losses or 0) + 1
                current_logs.append(
                    {
                        "senderId": "system",
                        "text": f"🏆 {reason_text}! {winner.name} wins.",
                        "timestamp": time.time(),
                    }
                )

                # Zero-sum ELO calculation for all real-player matches (Ranked is FREE for everyone)
                if not getattr(winner, "isBot", False) and not getattr(loser, "isBot", False):
                    k_factor = 32
                    winner_old = int(winner.elo or 1200)
                    loser_old = int(loser.elo or 1200)
                    expected_winner = 1 / (1 + 10 ** ((loser_old - winner_old) / 400))
                    win_gain = max(1, int(round(k_factor * (1 - expected_winner))))
                    winner_new = winner_old + win_gain
                    loser_new = max(100, loser_old - win_gain)
                    winner.elo = winner_new
                    loser.elo = loser_new
                    elo_delta = {
                        "winnerId": winner.id,
                        "loserId": loser.id,
                        "delta": win_gain,
                        "winnerOld": winner_old,
                        "winnerNew": winner_new,
                        "loserOld": loser_old,
                        "loserNew": loser_new,
                    }
                    current_logs.append(
                        {
                            "senderId": "system",
                            "text": f"📈 Ranked Update: {winner.name} (+{win_gain} ELO) | {loser.name} (-{win_gain} ELO)",
                            "timestamp": time.time(),
                        }
                    )
        else:
            current_logs.append(
                {
                    "senderId": "system",
                    "text": f"🤝 {reason_text} (Draw).",
                    "timestamp": time.time(),
                }
            )

        db_msg.chatLogs = current_logs
        flag_modified(db_msg, "chatLogs")

    db.commit()
    db.refresh(db_msg)

    event_payload = {
        "type": "MESSAGE_UPDATED",
        "messageId": db_msg.id,
        "status": db_msg.status,
        "winnerId": updates.winnerId if updates.status == "completed" else None,
        "reason": updates.reason,
        "eloDelta": elo_delta,
    }
    await manager.send_personal_message(event_payload, db_msg.senderId)
    await manager.send_personal_message(event_payload, db_msg.recipientId)
    return {"status": "success", "eloDelta": elo_delta}


@app.delete("/api/messages/{msg_id}")
async def delete_message(
    msg_id: str,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    db_msg = db.query(DBMessage).filter(DBMessage.id == msg_id).first()
    if not db_msg:
        raise HTTPException(status_code=404, detail="Match not found")
    if current_user["uid"] not in (db_msg.senderId, db_msg.recipientId):
        raise HTTPException(status_code=403, detail="Unauthorized")
    db.delete(db_msg)
    db.commit()
    return {"status": "success"}


@app.post("/api/report")
async def submit_report(
    report: ReportModel,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
    _: None = Depends(rate_limit_report),
):
    payload = _model_to_dict(report)
    payload["reporterId"] = current_user["uid"]
    db_report = DBReport(**payload)
    db.add(db_report)
    db.commit()
    return {"status": "Report received."}


# ==========================================
# 10. COMMAND CENTER HTML UI (XSS-HARDENED)
# ==========================================
@app.get("/admin", response_class=HTMLResponse)
async def admin_dashboard(
    _: None = Depends(rate_limit_admin),
    db: Session = Depends(get_db),
    admin_username: str = Depends(verify_admin),
):
    total_users = db.query(DBPlayer).count()
    online_users = db.query(DBPlayer).filter(DBPlayer.isOnline == True).count()
    total_matches = db.query(DBMessage).count()

    reports = db.query(DBReport).order_by(DBReport.timestamp.desc()).all()
    players = db.query(DBPlayer).order_by(DBPlayer.updatedAt.desc()).all()
    matches = db.query(DBMessage).order_by(DBMessage.timestamp.desc()).limit(20).all()

    matches_html = "".join(
        [
            f"""
        <tr class="border-b border-neutral-800 hover:bg-neutral-800 transition">
            <td class="py-2 px-3 text-xs">{html.escape(m.senderName or '')} ⚔ {html.escape(m.recipientName or '')}</td>
            <td class="py-2 px-3 text-xs truncate max-w-[150px]">{html.escape(m.location or '')}</td>
            <td class="py-2 px-3 text-xs"><span class="px-2 py-1 rounded {'bg-yellow-500/20 text-yellow-500' if m.status == 'pending' else 'bg-green-500/20 text-green-500'} font-bold uppercase">{html.escape(m.status or '')}</span></td>
        </tr>
        """
            for m in matches
        ]
    )

    reports_html = (
        "".join(
            [
                f"""
        <div class="bg-neutral-800 p-4 rounded-xl border-l-4 {'border-red-500' if (getattr(r, 'status', 'open') or 'open') == 'open' else 'border-neutral-600'} mb-3 shadow-lg">
            <div class="flex justify-between items-start gap-2">
                <div class="min-w-0">
                    <h3 class="font-bold text-red-400 text-sm truncate">Target ID: {html.escape(r.reportedUserId or '')} <span class="ml-2 text-[10px] uppercase px-1.5 py-0.5 rounded bg-neutral-900 text-neutral-300">{html.escape(getattr(r, 'status', 'open') or 'open')}</span></h3>
                    <p class="text-xs text-neutral-400 mt-1"><strong>Reason:</strong> {html.escape(r.reason or '')}</p>
                    <p class="text-neutral-300 mt-2 text-sm break-words">"{html.escape(r.details or '')}"</p>
                </div>
                <div class="flex gap-1.5 shrink-0">
                    <button onclick="reportAction({int(r.id)}, 'dismiss')" class="bg-neutral-700 hover:bg-neutral-600 text-white px-2.5 py-1.5 rounded text-xs font-bold transition">Dismiss</button>
                    <button onclick="reportAction({int(r.id)}, 'warn')" class="bg-yellow-600/30 hover:bg-yellow-600/50 text-yellow-300 border border-yellow-600/50 px-2.5 py-1.5 rounded text-xs font-bold transition">Warn</button>
                    <button onclick="reportAction({int(r.id)}, 'ban')" class="bg-red-600/30 hover:bg-red-600/50 text-red-300 border border-red-600/50 px-2.5 py-1.5 rounded text-xs font-bold transition">Ban</button>
                </div>
            </div>
        </div>
        """
                for r in reports
            ]
        )
        or "<p class='text-neutral-500 italic text-sm'>No active reports.</p>"
    )

    players_html = ""
    for p in players:
        fp = format_player(p)
        status_color = "text-green-500" if fp["isOnline"] else "text-neutral-600"
        badges = ""
        if fp["isPremium"]:
            badges += "<span class='text-[10px] bg-yellow-500/20 text-yellow-500 px-1 rounded ml-1 font-bold'>PRO</span>"
        if fp["hasRanked"]:
            badges += "<span class='text-[10px] bg-blue-500/20 text-blue-400 px-1 rounded ml-1'>Ranked</span>"
        if fp["isIncognito"]:
            badges += "<span class='text-[10px] bg-purple-500/20 text-purple-400 px-1 rounded ml-1'>Hidden</span>"
        if fp["isBot"]:
            badges += "<span class='text-[10px] bg-neutral-700 text-neutral-200 px-1 rounded ml-1 font-bold'>BOT</span>"
        if fp["isBanned"]:
            badges += "<span class='text-[10px] bg-red-600/30 text-red-400 px-1 rounded ml-1 font-bold'>BANNED</span>"

        player_json_attr = html.escape(
            json.dumps(
                {
                    "id": fp["id"],
                    "name": fp["name"],
                    "elo": fp["elo"],
                    "wins": fp["wins"],
                    "losses": fp["losses"],
                    "status": fp["status"],
                }
            ),
            quote=True,
        )

        players_html += f"""
        <tr class="border-b border-neutral-800 hover:bg-neutral-800 transition">
            <td class="py-3 px-4 flex items-center gap-3">
                <div class="w-2 h-2 rounded-full bg-current {status_color}"></div>
                <img src="{html.escape(fp['avatar'], quote=True)}" class="w-8 h-8 rounded-full border border-neutral-700 bg-neutral-900">
                <strong class="text-sm">{html.escape(fp['name'])} {badges}</strong>
            </td>
            <td class="py-3 px-4 text-xs font-mono text-neutral-500">{html.escape(fp['id'][:12])}...</td>
            <td class="py-3 px-4 text-sm font-bold text-yellow-500">ELO {fp['elo']} <span class="text-xs text-neutral-400 font-normal">({fp['wins']}W/{fp['losses']}L)</span></td>
            <td class="py-3 px-4 text-right flex justify-end gap-2">
                <button data-player="{player_json_attr}" onclick="openEditModalFromBtn(this)" class="bg-blue-600/20 hover:bg-blue-600/40 text-blue-400 border border-blue-600/50 px-3 py-1.5 rounded-lg text-xs font-bold transition">Edit</button>
                <button data-uid="{html.escape(fp['id'], quote=True)}" onclick="kickUser(this.dataset.uid)" class="bg-yellow-600/20 hover:bg-yellow-600/40 text-yellow-400 border border-yellow-600/50 px-3 py-1.5 rounded-lg text-xs font-bold transition" title="Force Offline">Kick</button>
                <button data-uid="{html.escape(fp['id'], quote=True)}" onclick="banUser(this.dataset.uid)" class="bg-red-600/20 hover:bg-red-600/40 text-red-400 border border-red-600/50 px-3 py-1.5 rounded-lg text-xs font-bold transition">Ban</button>
            </td>
        </tr>
        """

    page = f"""
    <!DOCTYPE html>
    <html lang="en" class="dark">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Chrono Chess Command Center</title>
        <script src="https://cdn.tailwindcss.com"></script>
        <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
        <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
        <script>tailwind.config = {{ darkMode: 'class' }}</script>
        <style>
            .leaflet-layer, .leaflet-control-zoom-in, .leaflet-control-zoom-out, .leaflet-control-attribution {{
                filter: invert(100%) hue-rotate(180deg) brightness(95%) contrast(90%);
            }}
        </style>
    </head>
    <body class="bg-neutral-950 text-neutral-200 font-sans min-h-screen selection:bg-yellow-500/30">

        <nav class="bg-neutral-900 border-b border-neutral-800 p-4 shadow-2xl sticky top-0 z-40">
            <div class="max-w-7xl mx-auto flex justify-between items-center flex-wrap gap-3">
                <div class="flex items-center gap-3">
                    <span class="text-2xl">🌍</span>
                    <h1 class="text-xl font-black uppercase tracking-wider text-white">Command <span class="text-yellow-500">Center</span></h1>
                </div>
                <div class="flex gap-3">
                    <div class="bg-neutral-950 border border-neutral-800 px-4 py-1.5 rounded-lg text-sm font-bold text-neutral-400">Total: <span class="text-white">{total_users}</span></div>
                    <div class="bg-green-500/10 border border-green-500/30 px-4 py-1.5 rounded-lg text-sm font-bold text-green-500">Online: <span>{online_users}</span></div>
                    <div class="bg-blue-500/10 border border-blue-500/30 px-4 py-1.5 rounded-lg text-sm font-bold text-blue-500">Matches: <span>{total_matches}</span></div>
                </div>
            </div>
        </nav>

        <div class="max-w-7xl mx-auto p-6 pt-8 grid grid-cols-1 lg:grid-cols-3 gap-6">
            <div class="lg:col-span-1 flex flex-col gap-6">
                <div class="bg-neutral-900 rounded-2xl border border-neutral-800 shadow-xl overflow-hidden flex flex-col h-[350px]">
                    <div class="p-3 bg-neutral-950 border-b border-neutral-800 font-bold text-sm uppercase tracking-wider flex justify-between items-center text-neutral-400">
                        <span>God's Eye Radar</span>
                        <div class="w-2 h-2 bg-green-500 rounded-full animate-ping"></div>
                    </div>
                    <div id="adminMap" class="flex-1 w-full bg-neutral-800"></div>
                </div>

                <div class="bg-neutral-900 rounded-2xl border border-neutral-800 p-5 shadow-xl">
                    <h3 class="font-bold text-sm uppercase tracking-wider mb-4 text-neutral-400">Server Controls</h3>
                    <div class="mb-5">
                        <label class="block text-xs font-bold text-neutral-500 mb-2">Global Broadcast Announcement</label>
                        <div class="flex gap-2">
                            <input type="text" id="broadcastText" placeholder="Message to all screens..." class="flex-1 bg-neutral-950 border border-neutral-700 rounded-lg p-2 text-sm text-white focus:ring-1 focus:ring-yellow-500 outline-none">
                            <button onclick="sendBroadcast()" class="bg-yellow-500 hover:bg-yellow-400 text-neutral-950 px-4 py-2 rounded-lg text-sm font-black uppercase transition">Send</button>
                        </div>
                    </div>

                    <div class="border-t border-neutral-800 pt-4">
                        <label class="block text-xs font-bold text-neutral-500 mb-2">Simulation Tools</label>
                        <button onclick="spawnBots()" class="w-full bg-purple-600/20 hover:bg-purple-600/40 text-purple-400 border border-purple-600/50 py-2.5 rounded-lg text-sm font-bold transition flex justify-center items-center gap-2">
                            <span>🤖</span> Spawn 5 Test Bots
                        </button>
                        <button onclick="clearBots()" class="w-full bg-red-600/20 hover:bg-red-600/40 text-red-400 border border-red-600/50 py-2.5 rounded-lg text-sm font-bold transition flex justify-center items-center gap-2 mt-2">
                            <span>🗑️</span> Clear All Bots
                        </button>
                    </div>
                </div>

                <div class="bg-neutral-900 rounded-2xl border border-neutral-800 shadow-xl overflow-hidden">
                    <div class="p-3 bg-neutral-950 border-b border-neutral-800 font-bold text-sm uppercase tracking-wider text-neutral-400">Live Match Surveillance</div>
                    <div class="max-h-[250px] overflow-y-auto">
                        <table class="w-full text-left">
                            <tbody class="divide-y divide-neutral-800">{matches_html}</tbody>
                        </table>
                    </div>
                </div>
            </div>

            <div class="lg:col-span-2 flex flex-col gap-6">
                <div class="bg-neutral-900 rounded-2xl border border-neutral-800 shadow-xl p-5">
                    <h2 class="text-lg font-black mb-4 flex items-center gap-2 text-white"><span class="text-red-500">⚠</span> Moderation Queue</h2>
                    <div class="max-h-[200px] overflow-y-auto pr-2">{reports_html}</div>
                </div>

                <div class="bg-neutral-900 rounded-2xl border border-neutral-800 shadow-xl overflow-hidden flex-1">
                    <div class="p-4 bg-neutral-950 border-b border-neutral-800 font-bold text-sm uppercase tracking-wider flex justify-between text-neutral-400">
                        <span>👥 Player Database</span>
                        <span class="text-xs font-normal">v{APP_VERSION}</span>
                    </div>
                    <div class="overflow-x-auto max-h-[500px] overflow-y-auto">
                        <table class="w-full text-left border-collapse whitespace-nowrap">
                            <thead class="bg-neutral-900 text-neutral-500 sticky top-0 z-10 shadow-sm">
                                <tr>
                                    <th class="py-3 px-4 font-bold text-xs uppercase tracking-wider">Player</th>
                                    <th class="py-3 px-4 font-bold text-xs uppercase tracking-wider">UID</th>
                                    <th class="py-3 px-4 font-bold text-xs uppercase tracking-wider">Stats</th>
                                    <th class="py-3 px-4 font-bold text-xs uppercase tracking-wider text-right">Actions</th>
                                </tr>
                            </thead>
                            <tbody>{players_html}</tbody>
                        </table>
                    </div>
                </div>
            </div>
        </div>

        <div id="editModal" class="hidden fixed inset-0 bg-black/80 backdrop-blur-sm flex items-center justify-center z-50 p-4">
            <div class="bg-neutral-900 border border-neutral-800 p-6 rounded-2xl w-full max-w-md shadow-2xl relative">
                <h3 class="font-black text-xl mb-6 text-white uppercase tracking-wide">Edit Player</h3>
                <input type="hidden" id="edit-id">
                <div class="mb-4">
                    <label class="block text-xs font-bold text-neutral-500 mb-1 uppercase">Display Name</label>
                    <input type="text" id="edit-name" class="w-full bg-neutral-950 border border-neutral-700 p-3 rounded-xl text-white outline-none">
                </div>
                <div class="grid grid-cols-3 gap-3 mb-4">
                    <div>
                        <label class="block text-xs font-bold text-neutral-500 mb-1 uppercase">ELO</label>
                        <input type="number" id="edit-elo" class="w-full bg-neutral-950 border border-neutral-700 p-3 rounded-xl text-white outline-none">
                    </div>
                    <div>
                        <label class="block text-xs font-bold text-neutral-500 mb-1 uppercase">Wins</label>
                        <input type="number" id="edit-wins" class="w-full bg-neutral-950 border border-neutral-700 p-3 rounded-xl text-white outline-none">
                    </div>
                    <div>
                        <label class="block text-xs font-bold text-neutral-500 mb-1 uppercase">Losses</label>
                        <input type="number" id="edit-losses" class="w-full bg-neutral-950 border border-neutral-700 p-3 rounded-xl text-white outline-none">
                    </div>
                </div>
                <div class="mb-6">
                    <label class="block text-xs font-bold text-neutral-500 mb-1 uppercase">Status Statement</label>
                    <input type="text" id="edit-status" class="w-full bg-neutral-950 border border-neutral-700 p-3 rounded-xl text-white outline-none">
                </div>
                <div class="flex justify-end gap-3 pt-2">
                    <button onclick="closeEditModal()" class="px-5 py-3 bg-neutral-800 hover:bg-neutral-700 text-white font-bold rounded-xl transition">Cancel</button>
                    <button onclick="submitEdit()" id="btn-save-edit" class="px-5 py-3 bg-blue-600 hover:bg-blue-500 text-white font-bold rounded-xl transition">Save</button>
                </div>
            </div>
        </div>

        <script>
            const map = L.map('adminMap').setView([43.5460, -80.2436], 12);
            L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{ maxZoom: 19 }}).addTo(map);

            function escapeHtml(str) {{
                return String(str || '').replace(/[&<>"']/g, s => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[s]));
            }}

            async function loadMapMarkers() {{
                const res = await fetch('/api/admin/players');
                if (!res.ok) return;
                const players = await res.json();
                const bounds = [];
                players.forEach(p => {{
                    if (p.coords && p.coords.lat != null && p.coords.lng != null && p.isOnline) {{
                        const icon = L.divIcon({{
                            className: 'bg-transparent',
                            html: `<div class="w-4 h-4 ${{p.isIncognito ? 'bg-purple-500' : 'bg-green-500'}} border-2 border-white rounded-full shadow-[0_0_10px_rgba(34,197,94,0.8)]"></div>`
                        }});
                        L.marker([p.coords.lat, p.coords.lng], {{icon}}).addTo(map)
                            .bindPopup(`<b class="text-neutral-900">${{escapeHtml(p.name)}}</b><br><span class="text-neutral-600">ELO: ${{p.elo}}</span>`);
                        bounds.push([p.coords.lat, p.coords.lng]);
                    }}
                }});
                if (bounds.length > 0) map.fitBounds(bounds, {{ padding: [30, 30], maxZoom: 13 }});
            }}
            loadMapMarkers();

            async function sendBroadcast() {{
                const msg = document.getElementById('broadcastText').value.trim();
                if (!msg) return;
                await fetch('/api/admin/broadcast', {{
                    method: 'POST',
                    headers: {{'Content-Type': 'application/json'}},
                    body: JSON.stringify({{message: msg}})
                }});
                document.getElementById('broadcastText').value = '';
                alert("Broadcast Sent!");
            }}

            async function spawnBots() {{
                const res = await fetch('/api/admin/spawn_bots', {{method: 'POST'}});
                if (res.ok) window.location.reload();
            }}

            async function clearBots() {{
                if (!confirm("Clear all bots?")) return;
                const res = await fetch('/api/admin/clear_bots', {{method: 'POST'}});
                if (res.ok) window.location.reload();
            }}

            async function dismissReport(id) {{
                if (!confirm("Dismiss report?")) return;
                const res = await fetch('/api/admin/reports/' + id, {{ method: 'DELETE' }});
                if (res.ok) window.location.reload();
            }}

            async function reportAction(id, action) {{
                if (!confirm("Apply action '" + action + "' to report #" + id + "?")) return;
                const res = await fetch('/api/admin/reports/' + id + '/action', {{
                    method: 'POST',
                    headers: {{ 'Content-Type': 'application/json' }},
                    body: JSON.stringify({{ action }})
                }});
                if (res.ok) window.location.reload();
            }}

            async function kickUser(id) {{
                if (!confirm("Force disconnect user?")) return;
                const res = await fetch('/api/admin/players/' + encodeURIComponent(id) + '/kick', {{ method: 'POST' }});
                if (res.ok) window.location.reload();
            }}

            async function banUser(id) {{
                if (!confirm("Permanently BAN user?")) return;
                const res = await fetch('/api/admin/players/' + encodeURIComponent(id), {{ method: 'DELETE' }});
                if (res.ok) window.location.reload();
            }}

            function openEditModalFromBtn(btn) {{
                const p = JSON.parse(btn.dataset.player);
                document.getElementById('edit-id').value = p.id;
                document.getElementById('edit-name').value = p.name;
                document.getElementById('edit-elo').value = p.elo;
                document.getElementById('edit-wins').value = p.wins;
                document.getElementById('edit-losses').value = p.losses;
                document.getElementById('edit-status').value = p.status;
                document.getElementById('editModal').classList.remove('hidden');
            }}

            function closeEditModal() {{ document.getElementById('editModal').classList.add('hidden'); }}

            async function submitEdit() {{
                const btn = document.getElementById('btn-save-edit');
                btn.innerText = "Saving..."; btn.disabled = true;
                const id = document.getElementById('edit-id').value;
                const payload = {{
                    name: document.getElementById('edit-name').value,
                    elo: parseInt(document.getElementById('edit-elo').value, 10),
                    wins: parseInt(document.getElementById('edit-wins').value, 10),
                    losses: parseInt(document.getElementById('edit-losses').value, 10),
                    status: document.getElementById('edit-status').value
                }};
                const res = await fetch('/api/admin/players/' + encodeURIComponent(id), {{
                    method: 'PATCH',
                    headers: {{ 'Content-Type': 'application/json' }},
                    body: JSON.stringify(payload)
                }});
                if (res.ok) window.location.reload();
                else {{ alert("Error saving player"); btn.innerText = "Save"; btn.disabled = false; }}
            }}
        </script>
    </body>
    </html>
    """
    return HTMLResponse(content=page)


# ==========================================
# 11. ADMIN TOOL API ENDPOINTS
# ==========================================
@app.get("/api/admin/players")
async def admin_list_players(db: Session = Depends(get_db), admin: str = Depends(verify_admin)):
    players = db.query(DBPlayer).order_by(DBPlayer.updatedAt.desc()).limit(500).all()
    return [format_player(p) for p in players]


@app.delete("/api/admin/reports/{report_id}")
async def dismiss_report(report_id: int, db: Session = Depends(get_db), admin: str = Depends(verify_admin)):
    report = db.query(DBReport).filter(DBReport.id == report_id).first()
    if report:
        db.delete(report)
        db.commit()
    return {"status": "success"}


@app.post("/api/admin/reports/{report_id}/action")
async def resolve_report_action(
    report_id: int,
    req: ReportActionRequest,
    db: Session = Depends(get_db),
    admin: str = Depends(verify_admin),
):
    report = db.query(DBReport).filter(DBReport.id == report_id).first()
    if not report:
        raise HTTPException(status_code=404, detail="Report not found")

    target = db.query(DBPlayer).filter(DBPlayer.id == report.reportedUserId).first()
    now = time.time()
    report.adminAction = req.action
    report.resolvedAt = now

    if req.action == "dismiss":
        report.status = "dismissed"
    elif req.action == "warn":
        report.status = "warned"
        if target:
            target.warnings = (getattr(target, "warnings", 0) or 0) + 1
            await manager.send_personal_message(
                {
                    "type": "SERVER_ANNOUNCEMENT",
                    "data": f"Moderation warning: please review {APP_NAME} community guidelines.",
                },
                target.id,
            )
    elif req.action == "ban":
        report.status = "banned"
        if target:
            target.isBanned = True
            target.isOnline = False
            target.lat = None
            target.lng = None
            target.locationUpdatedAt = None
            matchmaking_queue.pop(target.id, None)
            ws = manager.active_connections.get(target.id)
            if ws:
                try:
                    await ws.close(code=1008, reason="Account banned")
                except Exception:
                    pass
                manager.disconnect(target.id, ws)
            await manager.broadcast_radar_update(format_player(target))

    db.commit()
    return {"status": "success", "reportStatus": report.status}


@app.delete("/api/admin/players/{user_id}")
async def ban_player(user_id: str, db: Session = Depends(get_db), admin: str = Depends(verify_admin)):
    player = db.query(DBPlayer).filter(DBPlayer.id == user_id).first()
    if player:
        db.delete(player)
        db.commit()
        ws = manager.active_connections.get(user_id)
        if ws:
            try:
                await ws.close(code=1008, reason="Account banned")
            except Exception:
                pass
            manager.disconnect(user_id, ws)
    return {"status": "success"}


@app.post("/api/admin/players/{user_id}/kick")
async def kick_player(user_id: str, db: Session = Depends(get_db), admin: str = Depends(verify_admin)):
    player = db.query(DBPlayer).filter(DBPlayer.id == user_id).first()
    if player:
        player.isOnline = False
        player.lat = None
        player.lng = None
        player.locationUpdatedAt = None
        matchmaking_queue.pop(user_id, None)
        db.commit()
        ws = manager.active_connections.get(user_id)
        if ws:
            try:
                await ws.close(code=1008, reason="Kicked by Admin")
            except Exception:
                pass
            manager.disconnect(user_id, ws)
        await manager.broadcast_radar_update(format_player(player))
    return {"status": "success"}


@app.patch("/api/admin/players/{user_id}")
async def admin_update_player(
    user_id: str,
    updates: AdminPlayerUpdate,
    db: Session = Depends(get_db),
    admin: str = Depends(verify_admin),
):
    player = db.query(DBPlayer).filter(DBPlayer.id == user_id).first()
    if not player:
        raise HTTPException(status_code=404, detail="Player not found")
    for field, val in _model_to_dict(updates, exclude_unset=True).items():
        if hasattr(player, field):
            setattr(player, field, val)
    db.commit()
    db.refresh(player)
    await manager.broadcast_radar_update(format_player(player))
    return {"status": "success"}


@app.post("/api/admin/broadcast")
async def broadcast_msg(msg: BroadcastModel, admin: str = Depends(verify_admin)):
    await manager.broadcast_announcement(msg.message)
    return {"status": "sent"}


@app.post("/api/admin/spawn_bots")
async def spawn_bots(db: Session = Depends(get_db), admin: str = Depends(verify_admin)):
    if ENV == "production":
        raise HTTPException(status_code=403, detail="Test bots are disabled in production")
    base_lat, base_lng = 43.5460, -80.2436
    new_bots = []
    for i in range(5):
        bot_id = f"bot_{uuid.uuid4().hex[:8]}"
        bot = DBPlayer(
            id=bot_id,
            name=f"ChessBot Alpha {i + 1}",
            avatar=f"https://api.dicebear.com/9.x/bottts-neutral/svg?seed={bot_id}&backgroundColor=eab308",
            status="Practice bot (development only).",
            about="Automated radar test bot.",
            baseLocation="Guelph, ON",
            isOnline=True,
            lat=base_lat + random.uniform(-0.005, 0.005),
            lng=base_lng + random.uniform(-0.005, 0.005),
            wins=random.randint(0, 20),
            losses=random.randint(0, 15),
            elo=random.randint(800, 2200),
            platform="bot",
            linkedUsername="bot",
            hasRanked=False,
            isPremium=False,
            isIncognito=False,
            isBot=True,
            isBanned=False,
            ageConfirmed=True,
            ageConfirmedAt=time.time(),
            locationUpdatedAt=time.time(),
            updatedAt=time.time(),
        )
        db.add(bot)
        new_bots.append(bot)
    db.commit()

    for b in new_bots:
        await manager.broadcast_radar_update(format_player(b))
    return {"status": "spawned", "count": len(new_bots)}


@app.post("/api/admin/clear_bots")
async def clear_bots(db: Session = Depends(get_db), admin: str = Depends(verify_admin)):
    bots = db.query(DBPlayer).filter(DBPlayer.id.like("bot_%")).all()
    for b in bots:
        b.isOnline = False
        await manager.broadcast_radar_update(format_player(b))
        db.delete(b)
    db.commit()
    return {"status": "cleared"}


# ==========================================
# 12. WEBSOCKET ENDPOINT (AUTHENTICATED & RACE-CONDITION SAFE)
# ==========================================
@app.websocket("/ws/{user_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    user_id: str,
    token: Optional[str] = Query(default=None),
):
    # Verify token matches user_id and user is not banned
    try:
        user = await verify_auth_token(token or "")
        if user["uid"] != user_id:
            await websocket.close(code=1008, reason="Forbidden")
            return
        db = SessionLocal()
        try:
            db_player = db.query(DBPlayer).filter(DBPlayer.id == user_id).first()
            if db_player and getattr(db_player, "isBanned", False):
                await websocket.close(code=1008, reason="Account banned")
                return
        finally:
            db.close()
    except HTTPException:
        await websocket.close(code=1008, reason="Unauthorized")
        return

    await manager.connect(user_id, websocket)
    try:
        while True:
            data = await websocket.receive_json()
            if data.get("type") == "GPS_PING":
                coords = data.get("coords") or {}
                lat = coords.get("lat")
                lng = coords.get("lng")
                if (
                    isinstance(lat, (int, float))
                    and isinstance(lng, (int, float))
                    and -90.0 <= lat <= 90.0
                    and -180.0 <= lng <= 180.0
                ):
                    db = SessionLocal()
                    formatted_player = None
                    try:
                        db_player = db.query(DBPlayer).filter(DBPlayer.id == user_id).first()
                        if db_player and not getattr(db_player, "isBanned", False) and db_player.isOnline:
                            now_ts = time.time()
                            db_player.lat = float(lat)
                            db_player.lng = float(lng)
                            db_player.locationUpdatedAt = now_ts
                            db_player.updatedAt = now_ts
                            db.commit()
                            formatted_player = format_player(db_player)
                            blocked_peers = _get_blocked_peer_ids(db, user_id)
                        else:
                            blocked_peers = set()
                    finally:
                        db.close()

                    if formatted_player:
                        await manager.broadcast_radar_update(formatted_player, exclude_uids=blocked_peers)

            elif data.get("type") in ("REMATCH_OFFER", "REMATCH_ACCEPT", "REMATCH_DECLINE"):
                msg_type = data.get("type")
                game_id = str(data.get("gameId") or "").strip()
                if not game_id:
                    continue

                now_ts = time.time()
                new_match_to_dispatch = None
                notify_peer = None
                notify_self = None

                async with rematch_lock:
                    # Prune expired offers
                    expired_games = [
                        gid for gid, offer in rematch_offers.items() if float(offer.get("expiresAt", 0)) <= now_ts
                    ]
                    for gid in expired_games:
                        rematch_offers.pop(gid, None)

                    db = SessionLocal()
                    try:
                        prev_msg = db.query(DBMessage).filter(DBMessage.id == game_id).first()
                        if not prev_msg or user_id not in (prev_msg.senderId, prev_msg.recipientId):
                            notify_self = {"type": "REMATCH_DECLINE", "gameId": game_id, "reason": "Match not found"}
                        else:
                            opp_id = prev_msg.recipientId if prev_msg.senderId == user_id else prev_msg.senderId
                            me_player = db.query(DBPlayer).filter(DBPlayer.id == user_id).first()
                            opp_player = db.query(DBPlayer).filter(DBPlayer.id == opp_id).first()
                            blocked_peers = _get_blocked_peer_ids(db, user_id)

                            if (
                                not me_player
                                or not opp_player
                                or getattr(me_player, "isBanned", False)
                                or getattr(opp_player, "isBanned", False)
                                or opp_id in blocked_peers
                            ):
                                rematch_offers.pop(game_id, None)
                                notify_self = {"type": "REMATCH_DECLINE", "gameId": game_id, "reason": "Rematch unavailable"}
                            elif msg_type == "REMATCH_DECLINE":
                                existing = rematch_offers.pop(game_id, None)
                                if existing:
                                    notify_peer = (
                                        opp_id,
                                        {"type": "REMATCH_DECLINE", "gameId": game_id, "fromId": user_id, "reason": "Rematch declined"},
                                    )
                            else:
                                existing = rematch_offers.get(game_id)
                                # Mutual acceptance: either explicit REMATCH_ACCEPT against peer's active offer,
                                # or both players tapped REMATCH_OFFER within the 10s window
                                can_accept = (
                                    existing is not None
                                    and float(existing.get("expiresAt", 0)) > now_ts
                                    and existing.get("fromId") == opp_id
                                )
                                if msg_type == "REMATCH_ACCEPT" and not can_accept:
                                    rematch_offers.pop(game_id, None)
                                    notify_self = {"type": "REMATCH_DECLINE", "gameId": game_id, "reason": "Rematch offer expired"}
                                elif can_accept:
                                    rematch_offers.pop(game_id, None)
                                    # Ensure previous game is closed before spawning the swapped-color rematch
                                    if prev_msg.status != "completed":
                                        prev_msg.status = "completed"
                                        db.commit()
                                    # Swap colors relative to previous match (previous recipient becomes new White)
                                    prev_white_id = prev_msg.senderId
                                    new_white = opp_player if opp_player.id != prev_white_id else me_player
                                    new_black = me_player if new_white.id == opp_player.id else opp_player
                                    new_match_to_dispatch = _create_accepted_match_row(
                                        db,
                                        white_player=new_white,
                                        black_player=new_black,
                                        location=prev_msg.location or "Arena Rematch",
                                        fmt=prev_msg.format or "10+0 Rapid",
                                        text_msg="Instant Rematch!",
                                        is_hangout=bool(getattr(prev_msg, "isHangout", False)),
                                        hangout_code=getattr(prev_msg, "hangoutCode", None),
                                        room_theme=getattr(prev_msg, "roomTheme", None) or _get_player_active_theme(new_white),
                                    )
                                    matchmaking_queue.pop(me_player.id, None)
                                    matchmaking_queue.pop(opp_player.id, None)
                                else:
                                    expires_at = now_ts + REMATCH_OFFER_TTL_SECONDS
                                    rematch_offers[game_id] = {
                                        "fromId": user_id,
                                        "toId": opp_id,
                                        "expiresAt": expires_at,
                                    }
                                    notify_peer = (
                                        opp_id,
                                        {
                                            "type": "REMATCH_OFFER",
                                            "gameId": game_id,
                                            "fromId": user_id,
                                            "fromName": me_player.name or "Opponent",
                                            "expiresAt": expires_at,
                                            "ttlSeconds": int(REMATCH_OFFER_TTL_SECONDS),
                                        },
                                    )
                                    notify_self = {
                                        "type": "REMATCH_SENT",
                                        "gameId": game_id,
                                        "expiresAt": expires_at,
                                        "ttlSeconds": int(REMATCH_OFFER_TTL_SECONDS),
                                    }
                    finally:
                        db.close()

                if new_match_to_dispatch is not None:
                    await _dispatch_match_found(new_match_to_dispatch, is_rematch=True)
                if notify_peer is not None:
                    await manager.send_personal_message(notify_peer[1], notify_peer[0])
                if notify_self is not None:
                    await manager.send_personal_message(notify_self, user_id)

            elif data.get("type") in ("rtc_offer", "rtc_answer", "rtc_ice", "rtc_leave"):
                rtc_type = data.get("type")
                game_id = str(data.get("gameId") or "").strip()
                if not game_id:
                    continue
                target_peer_id = None
                db = SessionLocal()
                try:
                    room_msg = db.query(DBMessage).filter(DBMessage.id == game_id).first()
                    if room_msg and user_id in (room_msg.senderId, room_msg.recipientId):
                        peer_id = room_msg.recipientId if room_msg.senderId == user_id else room_msg.senderId
                        if peer_id not in _get_blocked_peer_ids(db, user_id):
                            # Strictly restrict WebRTC Facecam signaling to private Hangout rooms or accepted friends
                            if bool(getattr(room_msg, "isHangout", False)) or _are_accepted_friends(db, user_id, peer_id):
                                target_peer_id = peer_id
                finally:
                    db.close()

                if target_peer_id:
                    relay_payload: Dict[str, Any] = {
                        "type": rtc_type,
                        "gameId": game_id,
                        "fromId": user_id,
                    }
                    if rtc_type in ("rtc_offer", "rtc_answer") and data.get("sdp") is not None:
                        relay_payload["sdp"] = data.get("sdp")
                    elif rtc_type == "rtc_ice" and data.get("candidate") is not None:
                        relay_payload["candidate"] = data.get("candidate")
                    await manager.send_personal_message(relay_payload, target_peer_id)

    except WebSocketDisconnect:
        removed_active = manager.disconnect(user_id, websocket)
        if removed_active:
            matchmaking_queue.pop(user_id, None)
            # Clear any pending rematch offers involving the disconnected player
            cancelled_peers: List[Tuple[str, str]] = []
            async with rematch_lock:
                for gid, offer in list(rematch_offers.items()):
                    if offer.get("fromId") == user_id or offer.get("toId") == user_id:
                        peer = offer.get("toId") if offer.get("fromId") == user_id else offer.get("fromId")
                        rematch_offers.pop(gid, None)
                        if peer:
                            cancelled_peers.append((peer, gid))
            for peer_id, gid in cancelled_peers:
                asyncio.create_task(
                    manager.send_personal_message(
                        {"type": "REMATCH_DECLINE", "gameId": gid, "fromId": user_id, "reason": "Opponent disconnected"},
                        peer_id,
                    )
                )
            db = SessionLocal()
            formatted_player = None
            blocked_peers = set()
            rtc_notify_peers: List[Tuple[str, str]] = []
            try:
                active_hangouts = (
                    db.query(DBMessage)
                    .filter(
                        DBMessage.status == "accepted",
                        or_(DBMessage.senderId == user_id, DBMessage.recipientId == user_id),
                    )
                    .all()
                )
                for hm in active_hangouts:
                    peer_id = hm.recipientId if hm.senderId == user_id else hm.senderId
                    if bool(getattr(hm, "isHangout", False)) or _are_accepted_friends(db, user_id, peer_id):
                        rtc_notify_peers.append((peer_id, hm.id))
                db_player = db.query(DBPlayer).filter(DBPlayer.id == user_id).first()
                if db_player:
                    db_player.isOnline = False
                    db_player.lat = None
                    db_player.lng = None
                    db_player.locationUpdatedAt = None
                    db.commit()
                    formatted_player = format_player(db_player)
                    blocked_peers = _get_blocked_peer_ids(db, user_id)
            finally:
                db.close()

            for peer_id, gid in rtc_notify_peers:
                asyncio.create_task(
                    manager.send_personal_message(
                        {"type": "rtc_leave", "gameId": gid, "fromId": user_id},
                        peer_id,
                    )
                )
            if formatted_player:
                asyncio.create_task(manager.broadcast_radar_update(formatted_player, exclude_uids=blocked_peers))


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    host = os.getenv("HOST", "0.0.0.0")
    uvicorn.run(app, host=host, port=port)
