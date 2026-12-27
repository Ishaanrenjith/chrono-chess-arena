import base64
import os
import tempfile
from pathlib import Path

import pytest

# Configure isolated test environment BEFORE importing main so tests never touch localchess.db or .secret_key
_TEST_DB_DIR = tempfile.TemporaryDirectory()
_TEST_DB_PATH = Path(_TEST_DB_DIR.name) / "test_chronochess.db"

os.environ["ENV"] = "development"
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH.as_posix()}"
os.environ["SECRET_KEY"] = "test-secret-key-for-pytest-only-1234567890"
os.environ["ADMIN_USER"] = "admin"
os.environ["ADMIN_PASS"] = "test-admin-password"
os.environ["CORS_ORIGINS"] = "http://localhost:8000"
os.environ["ALLOW_FREE_BETA"] = "true"

from fastapi.testclient import TestClient

import main


@pytest.fixture(scope="session", autouse=True)
def cleanup_test_db():
    yield
    main.engine.dispose()
    _TEST_DB_DIR.cleanup()


@pytest.fixture(autouse=True)
def clean_state():
    """Reset database tables and rate limiters before each test."""
    main.Base.metadata.drop_all(bind=main.engine)
    main.Base.metadata.create_all(bind=main.engine)
    main.guest_rate_limiter.reset()
    main.report_rate_limiter.reset()
    main.admin_rate_limiter.reset()
    main.manager.active_connections.clear()
    yield


@pytest.fixture
def client():
    with TestClient(main.app) as c:
        yield c


def _auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _basic_auth_header(user: str, password: str) -> dict:
    raw = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {raw}"}


def _create_guest_player(client: TestClient, name: str, ranked: bool = False, pro: bool = False):
    guest_res = client.post("/api/auth/guest")
    assert guest_res.status_code == 200
    guest = guest_res.json()
    uid, token = guest["uid"], guest["token"]

    res = client.post(
        "/api/players",
        headers=_auth_header(token),
        json={
            "id": uid,
            "name": name,
            "status": "Ready to play",
            "baseLocation": "Test City",
            "isOnline": True,
            "ageConfirmed": True,
            "coords": {"lat": 43.546, "lng": -80.243},
        },
    )
    assert res.status_code == 200

    if pro:
        up = client.post(
            f"/api/players/{uid}/upgrade",
            headers=_auth_header(token),
            json={"tier": "pro"},
        )
        assert up.status_code == 200
    elif ranked:
        up = client.post(
            f"/api/players/{uid}/upgrade",
            headers=_auth_header(token),
            json={"tier": "ranked"},
        )
        assert up.status_code == 200

    return uid, token


# ==========================================
# 1. HEALTH, STATIC SERVING & PRODUCTION ENV VALIDATION
# ==========================================
def test_health_and_frontend_served(client):
    health = client.get("/api/health")
    assert health.status_code == 200
    data = health.json()
    assert data["status"] == "ok"
    assert data["database"] == "connected"

    home = client.get("/")
    assert home.status_code == 200
    assert "text/html" in home.headers["content-type"]
    assert "Chrono Chess" in home.text


def test_production_env_validation_fails_fast():
    # Missing all required production values
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        main.validate_production_env("production", "", "", ["*"], "")

    # Missing SECRET_KEY
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        main.validate_production_env(
            "production", "", "strong-pass", ["https://chronochess.app"], "postgresql://u:p@db/c"
        )

    # Missing ADMIN_PASS
    with pytest.raises(RuntimeError, match="ADMIN_PASS"):
        main.validate_production_env(
            "production", "strong-secret", "", ["https://chronochess.app"], "postgresql://u:p@db/c"
        )

    # Missing DATABASE_URL
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        main.validate_production_env(
            "production", "strong-secret", "strong-pass", ["https://chronochess.app"], ""
        )

    # Wildcard CORS forbidden in production
    with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
        main.validate_production_env(
            "production", "strong-secret", "strong-pass", ["*"], "postgresql://u:p@db/c"
        )

    with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
        main.validate_production_env(
            "production",
            "strong-secret",
            "strong-pass",
            ["https://chronochess.app", "*"],
            "postgresql://u:p@db/c",
        )

    # Empty CORS_ORIGINS forbidden in production
    with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
        main.validate_production_env(
            "production", "strong-secret", "strong-pass", [], "postgresql://u:p@db/c"
        )

    # Valid production configuration passes
    main.validate_production_env(
        "production",
        "strong-secret",
        "strong-pass",
        ["https://chronochess.app"],
        "postgresql://u:p@db/c",
    )

    # Non-production allows defaults
    main.validate_production_env("development", "", "", ["*"], "")

    # postgres:// normalization
    assert main.normalize_database_url("postgres://user:pass@host:5432/db") == "postgresql://user:pass@host:5432/db"
    assert main.normalize_database_url("postgresql://user:pass@host:5432/db") == "postgresql://user:pass@host:5432/db"


# ==========================================
# 2. AUTHENTICATION, GUEST TOKENS & AUTHORIZATION
# ==========================================
def test_guest_token_and_auth_enforcement(client):
    # Unauthenticated write is rejected
    unauth = client.post("/api/players", json={"id": "someone", "name": "Hacker"})
    assert unauth.status_code == 401

    # Malformed token is rejected
    bad_tok = client.post(
        "/api/players",
        headers=_auth_header("not.a.valid.jwt"),
        json={"id": "someone", "name": "Hacker"},
    )
    assert bad_tok.status_code == 401

    # Guest token works for own profile
    uid_a, tok_a = _create_guest_player(client, "Alice")
    uid_b, tok_b = _create_guest_player(client, "Bob")

    # Cross-user profile modification is forbidden
    hijack = client.patch(
        f"/api/players/{uid_a}",
        headers=_auth_header(tok_b),
        json={"name": "Pwned"},
    )
    assert hijack.status_code == 403

    # Cross-user inbox read is forbidden
    snoop = client.get(f"/api/messages/{uid_a}", headers=_auth_header(tok_b))
    assert snoop.status_code == 403


def test_hide_from_map_is_free_and_hides_player(client):
    uid_a, tok_a = _create_guest_player(client, "Alice", pro=False)
    uid_b, tok_b = _create_guest_player(client, "Bob", pro=False)

    # Non-PRO user CAN enable hide-from-map (free for everyone)
    ok = client.patch(
        f"/api/players/{uid_b}",
        headers=_auth_header(tok_b),
        json={"isIncognito": True},
    )
    assert ok.status_code == 200

    # Alice cannot see hidden Bob in /api/players
    list_for_alice = client.get("/api/players", headers=_auth_header(tok_a)).json()
    assert all(p["id"] != uid_b for p in list_for_alice)

    # Bob still sees himself (with no coords broadcast)
    list_for_bob = client.get("/api/players", headers=_auth_header(tok_b)).json()
    assert any(p["id"] == uid_b for p in list_for_bob)


# ==========================================
# 3. MATCH LIFECYCLE, CHAT RESTRICTIONS & ELO INTEGRITY
# ==========================================
def test_match_lifecycle_chat_guards_and_elo(client):
    uid_w, tok_w = _create_guest_player(client, "WhitePlayer", ranked=True)
    uid_b, tok_b = _create_guest_player(client, "BlackPlayer", ranked=True)
    uid_c, tok_c = _create_guest_player(client, "Spectator")

    # Cannot challenge self
    self_challenge = client.post(
        "/api/messages",
        headers=_auth_header(tok_w),
        json={
            "senderId": uid_w,
            "recipientId": uid_w,
            "senderName": "WhitePlayer",
            "recipientName": "WhitePlayer",
        },
    )
    assert self_challenge.status_code == 400

    # Create valid match request
    create_res = client.post(
        "/api/messages",
        headers=_auth_header(tok_w),
        json={
            "senderId": uid_w,
            "recipientId": uid_b,
            "senderName": "WhitePlayer",
            "recipientName": "BlackPlayer",
            "location": "Arena",
            "time": "Now",
            "format": "10+0",
            "text": "Good luck!",
        },
    )
    assert create_res.status_code == 200
    msg_id = create_res.json()["messageId"]

    # Sender cannot accept their own challenge
    self_accept = client.patch(
        f"/api/messages/{msg_id}",
        headers=_auth_header(tok_w),
        json={"status": "accepted"},
    )
    assert self_accept.status_code == 403

    # Recipient accepts challenge
    accept = client.patch(
        f"/api/messages/{msg_id}",
        headers=_auth_header(tok_b),
        json={"status": "accepted", "read": True},
    )
    assert accept.status_code == 200

    # Non-participant cannot post chat/moves
    intruder = client.post(
        f"/api/messages/{msg_id}/chat",
        headers=_auth_header(tok_c),
        json={"senderId": uid_c, "text": "FEN:fake"},
    )
    assert intruder.status_code == 403

    # Participant can post move
    move_res = client.post(
        f"/api/messages/{msg_id}/chat",
        headers=_auth_header(tok_w),
        json={"senderId": uid_w, "text": "FEN:rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"},
    )
    assert move_res.status_code == 200

    # Invalid winnerId rejected
    bad_winner = client.patch(
        f"/api/messages/{msg_id}",
        headers=_auth_header(tok_w),
        json={"status": "completed", "winnerId": uid_c},
    )
    assert bad_winner.status_code == 400

    # Complete match with White as winner
    comp = client.patch(
        f"/api/messages/{msg_id}",
        headers=_auth_header(tok_w),
        json={"status": "completed", "winnerId": uid_w, "reason": "Checkmate"},
    )
    assert comp.status_code == 200
    delta = comp.json()["eloDelta"]["delta"]
    assert delta == 16  # Equal 1200 ELO with K=32 -> +16 / -16

    # Re-completing match is idempotent (no ELO farming)
    comp_again = client.patch(
        f"/api/messages/{msg_id}",
        headers=_auth_header(tok_w),
        json={"status": "completed", "winnerId": uid_w, "reason": "Checkmate"},
    )
    assert comp_again.status_code == 200
    assert comp_again.json()["eloDelta"] is None

    white_profile = client.get(f"/api/players/{uid_w}").json()
    black_profile = client.get(f"/api/players/{uid_b}").json()
    assert white_profile["elo"] == 1216
    assert white_profile["wins"] == 1
    assert white_profile["losses"] == 0
    assert black_profile["elo"] == 1184
    assert black_profile["wins"] == 0
    assert black_profile["losses"] == 1

    # Posting chats/moves to a completed match is rejected
    late_chat = client.post(
        f"/api/messages/{msg_id}/chat",
        headers=_auth_header(tok_w),
        json={"senderId": uid_w, "text": "Too late"},
    )
    assert late_chat.status_code == 400


def test_declined_match_rejects_chat_and_chat_log_cap(client, monkeypatch):
    uid_w, tok_w = _create_guest_player(client, "White")
    uid_b, tok_b = _create_guest_player(client, "Black")

    # Match 1: declined match rejects chat
    m1 = client.post(
        "/api/messages",
        headers=_auth_header(tok_w),
        json={
            "senderId": uid_w,
            "recipientId": uid_b,
            "senderName": "White",
            "recipientName": "Black",
        },
    ).json()["messageId"]
    assert (
        client.patch(
            f"/api/messages/{m1}",
            headers=_auth_header(tok_b),
            json={"status": "declined"},
        ).status_code
        == 200
    )
    declined_chat = client.post(
        f"/api/messages/{m1}/chat",
        headers=_auth_header(tok_w),
        json={"senderId": uid_w, "text": "hello?"},
    )
    assert declined_chat.status_code == 400

    # Match 2: chat log cap enforced
    monkeypatch.setattr(main, "MAX_CHAT_LOGS", 2)
    m2 = client.post(
        "/api/messages",
        headers=_auth_header(tok_w),
        json={
            "senderId": uid_w,
            "recipientId": uid_b,
            "senderName": "White",
            "recipientName": "Black",
        },
    ).json()["messageId"]
    client.patch(f"/api/messages/{m2}", headers=_auth_header(tok_b), json={"status": "accepted"})

    assert (
        client.post(
            f"/api/messages/{m2}/chat",
            headers=_auth_header(tok_w),
            json={"senderId": uid_w, "text": "msg 1"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/messages/{m2}/chat",
            headers=_auth_header(tok_b),
            json={"senderId": uid_b, "text": "msg 2"},
        ).status_code
        == 200
    )
    capped = client.post(
        f"/api/messages/{m2}/chat",
        headers=_auth_header(tok_w),
        json={"senderId": uid_w, "text": "msg 3"},
    )
    assert capped.status_code == 400
    assert "limit" in capped.json()["detail"].lower()


def test_rematch_after_completed_or_declined_and_active_guard(client):
    uid_a, tok_a = _create_guest_player(client, "AliceRematch")
    uid_b, tok_b = _create_guest_player(client, "BobRematch")

    # Unlock Ranked mode for both players so ELO updates across both matches
    assert client.post(f"/api/players/{uid_a}/upgrade", headers=_auth_header(tok_a), json={"tier": "ranked"}).status_code == 200
    assert client.post(f"/api/players/{uid_b}/upgrade", headers=_auth_header(tok_b), json={"tier": "ranked"}).status_code == 200

    # Match 1: Alice challenges Bob
    create_1 = client.post(
        "/api/messages",
        headers=_auth_header(tok_a),
        json={
            "senderId": uid_a,
            "recipientId": uid_b,
            "senderName": "AliceRematch",
            "recipientName": "BobRematch",
        },
    )
    assert create_1.status_code == 200
    m1_id = create_1.json()["messageId"]
    assert create_1.json()["message"]["chatLogs"] == []

    # Duplicate active challenge while pending (in either direction) is blocked with 409
    dup_pending_ab = client.post(
        "/api/messages",
        headers=_auth_header(tok_a),
        json={"senderId": uid_a, "recipientId": uid_b, "senderName": "AliceRematch", "recipientName": "BobRematch"},
    )
    assert dup_pending_ab.status_code == 409
    dup_pending_ba = client.post(
        "/api/messages",
        headers=_auth_header(tok_b),
        json={"senderId": uid_b, "recipientId": uid_a, "senderName": "BobRematch", "recipientName": "AliceRematch"},
    )
    assert dup_pending_ba.status_code == 409

    # Bob accepts Match 1; duplicate active challenge while accepted is also blocked with 409
    assert client.patch(f"/api/messages/{m1_id}", headers=_auth_header(tok_b), json={"status": "accepted"}).status_code == 200
    dup_accepted = client.post(
        "/api/messages",
        headers=_auth_header(tok_a),
        json={"senderId": uid_a, "recipientId": uid_b, "senderName": "AliceRematch", "recipientName": "BobRematch"},
    )
    assert dup_accepted.status_code == 409

    # Play a move on Match 1 and complete it with Alice winning
    assert (
        client.post(
            f"/api/messages/{m1_id}/chat",
            headers=_auth_header(tok_a),
            json={"senderId": uid_a, "text": 'MOVE:{"fen":"rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1","w":595,"b":600}'},
        ).status_code
        == 200
    )
    fin_1 = client.patch(
        f"/api/messages/{m1_id}",
        headers=_auth_header(tok_a),
        json={"status": "completed", "winnerId": uid_a, "reason": "Checkmate"},
    )
    assert fin_1.status_code == 200
    delta_1 = fin_1.json()["eloDelta"]["delta"]
    assert delta_1 > 0
    a_after_1 = client.get(f"/api/players/{uid_a}", headers=_auth_header(tok_a)).json()
    b_after_1 = client.get(f"/api/players/{uid_b}", headers=_auth_header(tok_b)).json()
    assert a_after_1["elo"] == 1200 + delta_1
    assert b_after_1["elo"] == 1200 - delta_1
    assert a_after_1["wins"] == 1 and b_after_1["losses"] == 1

    # Match 2 (Immediate Rematch): Bob challenges Alice immediately after Match 1 completes
    create_2 = client.post(
        "/api/messages",
        headers=_auth_header(tok_b),
        json={
            "senderId": uid_b,
            "recipientId": uid_a,
            "senderName": "BobRematch",
            "recipientName": "AliceRematch",
            "text": "Rematch!",
        },
    )
    assert create_2.status_code == 200
    m2_id = create_2.json()["messageId"]
    assert m2_id != m1_id
    assert create_2.json()["message"]["chatLogs"] == []
    assert create_2.json()["message"]["status"] == "pending"

    # Alice accepts Match 2, moves happen cleanly, and Bob wins the rematch
    assert client.patch(f"/api/messages/{m2_id}", headers=_auth_header(tok_a), json={"status": "accepted"}).status_code == 200
    assert (
        client.post(
            f"/api/messages/{m2_id}/chat",
            headers=_auth_header(tok_b),
            json={"senderId": uid_b, "text": 'MOVE:{"fen":"rnbqkbnr/pppppppp/8/8/3P4/8/PPP1PPPP/RNBQKBNR b KQkq d3 0 1","w":599,"b":600}'},
        ).status_code
        == 200
    )
    fin_2 = client.patch(
        f"/api/messages/{m2_id}",
        headers=_auth_header(tok_b),
        json={"status": "completed", "winnerId": uid_b, "reason": "Checkmate"},
    )
    assert fin_2.status_code == 200
    delta_2 = fin_2.json()["eloDelta"]["delta"]
    assert delta_2 > 0
    a_after_2 = client.get(f"/api/players/{uid_a}", headers=_auth_header(tok_a)).json()
    b_after_2 = client.get(f"/api/players/{uid_b}", headers=_auth_header(tok_b)).json()
    assert a_after_2["elo"] == a_after_1["elo"] - delta_2
    assert b_after_2["elo"] == b_after_1["elo"] + delta_2
    assert a_after_2["wins"] == 1 and a_after_2["losses"] == 1
    assert b_after_2["wins"] == 1 and b_after_2["losses"] == 1

    # Match 3: cancelled match also allows challenging the same opponent again immediately
    create_3 = client.post(
        "/api/messages",
        headers=_auth_header(tok_a),
        json={"senderId": uid_a, "recipientId": uid_b, "senderName": "AliceRematch", "recipientName": "BobRematch"},
    )
    assert create_3.status_code == 200
    m3_id = create_3.json()["messageId"]
    assert client.patch(f"/api/messages/{m3_id}", headers=_auth_header(tok_a), json={"status": "cancelled"}).status_code == 200
    create_4 = client.post(
        "/api/messages",
        headers=_auth_header(tok_a),
        json={"senderId": uid_a, "recipientId": uid_b, "senderName": "AliceRematch", "recipientName": "BobRematch"},
    )
    assert create_4.status_code == 200
    assert create_4.json()["messageId"] not in (m1_id, m2_id, m3_id)


def test_simultaneous_matchmaking_auto_pair_global_and_no_self_match(client):
    # Ensure queue starts empty
    main.matchmaking_queue.clear()

    # Create two offline desktop players with NO GPS coordinates (coords=None, isOnline=False)
    uid_a, tok_a = _create_guest_player(client, "QueueAlice")
    uid_b, tok_b = _create_guest_player(client, "QueueBob")
    assert client.patch(f"/api/players/{uid_a}", headers=_auth_header(tok_a), json={"isOnline": False}).status_code == 200
    assert client.patch(f"/api/players/{uid_b}", headers=_auth_header(tok_b), json={"isOnline": False}).status_code == 200

    # Alice joins matchmaking -> auto-marked online and placed in queue
    j1 = client.post("/api/matchmaking/join", headers=_auth_header(tok_a))
    assert j1.status_code == 200
    assert j1.json()["status"] == "searching"
    assert client.get(f"/api/players/{uid_a}", headers=_auth_header(tok_a)).json()["isOnline"] is True

    # Same UID joining again from a second tab NEVER self-matches
    j1_dup = client.post("/api/matchmaking/join", headers=_auth_header(tok_a))
    assert j1_dup.status_code == 200
    assert j1_dup.json()["status"] == "searching"

    # Bob joins matchmaking at the same time (no GPS coords) -> auto-marked online and immediately paired globally with Alice!
    j2 = client.post("/api/matchmaking/join", headers=_auth_header(tok_b))
    assert j2.status_code == 200
    body2 = j2.json()
    assert body2["status"] == "matched"
    assert body2["color"] == "b"
    m1_id = body2["messageId"]
    assert body2["message"]["status"] == "accepted"
    assert body2["message"]["senderId"] == uid_a
    assert body2["message"]["recipientId"] == uid_b
    assert body2["message"]["chatLogs"] == []
    assert client.get(f"/api/players/{uid_b}", headers=_auth_header(tok_b)).json()["isOnline"] is True

    # Complete Match 1, then verify both can immediately queue and auto-pair again for a fresh rematch!
    assert (
        client.patch(
            f"/api/messages/{m1_id}",
            headers=_auth_header(tok_a),
            json={"status": "completed", "winnerId": uid_a, "reason": "Checkmate"},
        ).status_code
        == 200
    )

    r1 = client.post("/api/matchmaking/join", headers=_auth_header(tok_b))
    assert r1.status_code == 200 and r1.json()["status"] == "searching"
    r2 = client.post("/api/matchmaking/join", headers=_auth_header(tok_a))
    assert r2.status_code == 200 and r2.json()["status"] == "matched"
    assert r2.json()["messageId"] != m1_id
    assert r2.json()["message"]["chatLogs"] == []

    # Verify /leave cleanly removes a queued player
    uid_c, tok_c = _create_guest_player(client, "QueueCharlie")
    assert client.post("/api/matchmaking/join", headers=_auth_header(tok_c)).json()["status"] == "searching"
    assert client.post("/api/matchmaking/leave", headers=_auth_header(tok_c)).json()["status"] == "left"
    assert uid_c not in main.matchmaking_queue


# ==========================================
# 4. MARKET IMAGE URL & INPUT VALIDATION
# ==========================================
@pytest.mark.parametrize(
    "image_url,expected_status",
    [
        ("https://example.com/board.png", 200),
        ("http://example.com/board.jpg", 200),
        ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUA", 200),
        ("data:image/jpeg;base64,/9j/4AAQSkZJRg==", 200),
        ("data:image/webp;base64,UklGRh4AAABXRUJQ", 200),
        ("", 200),
        ("javascript:alert(1)", 422),
        ("data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=", 422),
        ("data:text/html;base64,PHNjcmlwdD4=", 422),
        ("ftp://example.com/board.png", 422),
    ],
)
def test_market_item_image_url_validation(client, image_url, expected_status):
    uid, token = _create_guest_player(client, "Seller")
    res = client.post(
        "/api/market",
        headers=_auth_header(token),
        json={
            "sellerId": uid,
            "sellerName": "Seller",
            "sellerAvatar": "https://example.com/avatar.png",
            "title": "Staunton Chess Set",
            "price": 49.99,
            "description": "Weighted wooden pieces",
            "imageUrl": image_url,
            "coords": {"lat": 43.54, "lng": -80.24},
        },
    )
    assert res.status_code == expected_status


# ==========================================
# 5. IP-BASED RATE LIMITING
# ==========================================
def test_rate_limiting_guest_report_and_admin(client, monkeypatch):
    # Tighten limits for fast deterministic testing
    monkeypatch.setattr(main.guest_rate_limiter, "max_requests", 2)
    monkeypatch.setattr(main.report_rate_limiter, "max_requests", 2)
    monkeypatch.setattr(main.admin_rate_limiter, "max_requests", 2)

    # /api/auth/guest rate limit
    assert client.post("/api/auth/guest").status_code == 200
    g2 = client.post("/api/auth/guest")
    assert g2.status_code == 200
    limited_guest = client.post("/api/auth/guest")
    assert limited_guest.status_code == 429
    assert "Retry-After" in limited_guest.headers

    # /api/report rate limit
    uid, token = g2.json()["uid"], g2.json()["token"]
    report_payload = {
        "reporterId": uid,
        "reportedUserId": "other_user",
        "reason": "Spam",
        "details": "Repeated challenges",
    }
    assert client.post("/api/report", headers=_auth_header(token), json=report_payload).status_code == 200
    assert client.post("/api/report", headers=_auth_header(token), json=report_payload).status_code == 200
    limited_report = client.post("/api/report", headers=_auth_header(token), json=report_payload)
    assert limited_report.status_code == 429

    # /admin rate limit (triggers even on unauthorized attempts)
    bad_admin = _basic_auth_header("admin", "wrong-password")
    assert client.get("/admin", headers=bad_admin).status_code == 401
    assert client.get("/admin", headers=bad_admin).status_code == 401
    limited_admin = client.get("/admin", headers=bad_admin)
    assert limited_admin.status_code == 429


# ==========================================
# 6. ADMIN AUTH, XSS ESCAPING & WEBSOCKET AUTH
# ==========================================
def test_admin_auth_and_xss_escaping(client):
    uid, token = _create_guest_player(client, "<script>alert('xss')</script>")

    # Rejects wrong credentials
    assert client.get("/admin", headers=_basic_auth_header("admin", "bad")).status_code == 401

    # Accepts valid credentials and escapes malicious name
    ok = client.get("/admin", headers=_basic_auth_header("admin", "test-admin-password"))
    assert ok.status_code == 200
    assert "<script>alert('xss')</script>" not in ok.text
    assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in ok.text


def test_websocket_authentication(client):
    uid_a, tok_a = _create_guest_player(client, "WSAlice")
    uid_b, tok_b = _create_guest_player(client, "WSBob")

    # Missing token closes with 1008
    with pytest.raises(Exception):
        with client.websocket_connect(f"/ws/{uid_a}") as ws:
            ws.receive_text()

    # Wrong user's token closes with 1008
    with pytest.raises(Exception):
        with client.websocket_connect(f"/ws/{uid_a}?token={tok_b}") as ws:
            ws.receive_text()

    # Valid token connects and handles GPS_PING
    with client.websocket_connect(f"/ws/{uid_a}?token={tok_a}") as ws:
        ws.send_json({"type": "GPS_PING", "coords": {"lat": 43.55, "lng": -80.25}})

    # After disconnect, player is marked offline and stored coordinates are cleared
    after = client.get(f"/api/players/{uid_a}").json()
    assert after["isOnline"] is False
    assert after["coords"] is None


# ==========================================
# 7. PHASE 1: SAFETY, PRIVACY, BLOCKS, BOTS & MODERATION
# ==========================================
def test_approximate_coordinates_never_exact_rest_and_websocket(client):
    exact_lat, exact_lng = 43.546123, -80.243987
    uid_a, tok_a = _create_guest_player(client, "GeoAlice")
    uid_b, tok_b = _create_guest_player(client, "GeoBob")

    res = client.patch(
        f"/api/players/{uid_a}",
        headers=_auth_header(tok_a),
        json={"isOnline": True, "coords": {"lat": exact_lat, "lng": exact_lng}},
    )
    assert res.status_code == 200
    coords_patch = res.json()["player"]["coords"]
    assert coords_patch is not None
    assert (coords_patch["lat"], coords_patch["lng"]) != (round(exact_lat, 4), round(exact_lng, 4))
    assert abs(coords_patch["lat"] - exact_lat) <= 0.02
    assert abs(coords_patch["lng"] - exact_lng) <= 0.02

    # Stable across refreshes (no jitter)
    coords_get = client.get(f"/api/players/{uid_a}", headers=_auth_header(tok_b)).json()["coords"]
    assert coords_get == coords_patch

    # Never exact in /api/players list or /api/admin/players
    for p in client.get("/api/players", headers=_auth_header(tok_b)).json():
        if p["id"] == uid_a:
            assert p["coords"] == coords_patch
    admin_players = client.get(
        "/api/admin/players", headers=_basic_auth_header("admin", "test-admin-password")
    ).json()
    for p in admin_players:
        if p["id"] == uid_a:
            assert p["coords"] == coords_patch

    # Never exact in WebSocket RADAR_UPDATE payload
    with client.websocket_connect(f"/ws/{uid_b}?token={tok_b}") as ws_b:
        with client.websocket_connect(f"/ws/{uid_a}?token={tok_a}") as ws_a:
            ws_a.send_json({"type": "GPS_PING", "coords": {"lat": exact_lat, "lng": exact_lng}})
            ws_msg = ws_b.receive_json()
            assert ws_msg["type"] == "RADAR_UPDATE"
            ws_coords = ws_msg["data"]["coords"]
            assert ws_coords is not None
            assert (ws_coords["lat"], ws_coords["lng"]) != (round(exact_lat, 4), round(exact_lng, 4))
            assert ws_coords == coords_patch

    # Going offline clears stored coordinates on the server
    client.patch(f"/api/players/{uid_a}", headers=_auth_header(tok_a), json={"isOnline": False})
    db = main.SessionLocal()
    try:
        row = db.query(main.DBPlayer).filter(main.DBPlayer.id == uid_a).first()
        assert row.lat is None and row.lng is None
    finally:
        db.close()


def test_blocks_enforce_mutual_invisibility_and_matchmaking(client):
    main.matchmaking_queue.clear()
    uid_a, tok_a = _create_guest_player(client, "BlockAlice")
    uid_b, tok_b = _create_guest_player(client, "BlockBob")

    # Alice blocks Bob
    blk = client.post(f"/api/blocks/{uid_b}", headers=_auth_header(tok_a))
    assert blk.status_code == 200
    assert any(b["userId"] == uid_b for b in client.get("/api/blocks", headers=_auth_header(tok_a)).json())

    # Mutual invisibility on /api/players and /api/players/{id}
    assert all(p["id"] != uid_b for p in client.get("/api/players", headers=_auth_header(tok_a)).json())
    assert all(p["id"] != uid_a for p in client.get("/api/players", headers=_auth_header(tok_b)).json())
    assert client.get(f"/api/players/{uid_a}", headers=_auth_header(tok_b)).status_code == 404

    # Cannot challenge each other
    ch = client.post(
        "/api/messages",
        headers=_auth_header(tok_b),
        json={"senderId": uid_b, "recipientId": uid_a, "senderName": "BlockBob", "recipientName": "BlockAlice"},
    )
    assert ch.status_code == 403

    # Never paired by matchmaking
    assert client.post("/api/matchmaking/join", headers=_auth_header(tok_a)).json()["status"] == "searching"
    assert client.post("/api/matchmaking/join", headers=_auth_header(tok_b)).json()["status"] == "searching"

    # Unblocking restores visibility
    assert client.delete(f"/api/blocks/{uid_b}", headers=_auth_header(tok_a)).status_code == 200
    assert any(p["id"] == uid_b for p in client.get("/api/players", headers=_auth_header(tok_a)).json())


def test_bots_disabled_in_production_and_labeled_in_dev(client, monkeypatch):
    admin_hdr = _basic_auth_header("admin", "test-admin-password")
    # Disabled in production
    monkeypatch.setattr(main, "ENV", "production")
    blocked_prod = client.post("/api/admin/spawn_bots", headers=admin_hdr)
    assert blocked_prod.status_code == 403

    # Allowed in dev, clearly labelled as bot (never chesscom)
    monkeypatch.setattr(main, "ENV", "development")
    ok_dev = client.post("/api/admin/spawn_bots", headers=admin_hdr)
    assert ok_dev.status_code == 200
    players = client.get("/api/players").json()
    bots = [p for p in players if p["id"].startswith("bot_")]
    assert len(bots) == 5
    for b in bots:
        assert b["isBot"] is True
        assert b["platform"] == "bot"


def test_age_gate_legal_pages_moderation_and_report_actions(client):
    # Age gate enforced on new player creation
    g = client.post("/api/auth/guest").json()
    no_age = client.post(
        "/api/players",
        headers=_auth_header(g["token"]),
        json={"id": g["uid"], "name": "TooYoung", "ageConfirmed": False},
    )
    assert no_age.status_code == 400
    assert "years old" in no_age.json()["detail"]

    # Legal pages exist and carry draft banner
    for path in ("/terms", "/privacy", "/safety"):
        page = client.get(path)
        assert page.status_code == 200
        assert "DRAFT" in page.text

    # Profanity filter on profile and chat
    bad_profile = client.post(
        "/api/players",
        headers=_auth_header(g["token"]),
        json={"id": g["uid"], "name": "fuck this", "ageConfirmed": True},
    )
    assert bad_profile.status_code == 400

    uid_a, tok_a = _create_guest_player(client, "ModAlice")
    uid_b, tok_b = _create_guest_player(client, "ModBob")
    m_id = client.post(
        "/api/messages",
        headers=_auth_header(tok_a),
        json={"senderId": uid_a, "recipientId": uid_b, "senderName": "ModAlice", "recipientName": "ModBob"},
    ).json()["messageId"]
    client.patch(f"/api/messages/{m_id}", headers=_auth_header(tok_b), json={"status": "accepted"})
    bad_chat = client.post(
        f"/api/messages/{m_id}/chat",
        headers=_auth_header(tok_a),
        json={"senderId": uid_a, "text": "you are shit"},
    )
    assert bad_chat.status_code == 400

    # Report -> admin warn -> admin ban
    rep = client.post(
        "/api/report",
        headers=_auth_header(tok_a),
        json={"reporterId": uid_a, "reportedUserId": uid_b, "reason": "harassment", "details": "Rude in chat"},
    )
    assert rep.status_code == 200
    db = main.SessionLocal()
    try:
        report_id = db.query(main.DBReport).order_by(main.DBReport.id.desc()).first().id
    finally:
        db.close()

    admin_hdr = _basic_auth_header("admin", "test-admin-password")
    warn_res = client.post(f"/api/admin/reports/{report_id}/action", headers=admin_hdr, json={"action": "warn"})
    assert warn_res.status_code == 200 and warn_res.json()["reportStatus"] == "warned"
    ban_res = client.post(f"/api/admin/reports/{report_id}/action", headers=admin_hdr, json={"action": "ban"})
    assert ban_res.status_code == 200 and ban_res.json()["reportStatus"] == "banned"

    # Banned user cannot update profile or appear to others
    assert client.patch(f"/api/players/{uid_b}", headers=_auth_header(tok_b), json={"status": "back"}).status_code == 403
    assert all(p["id"] != uid_b for p in client.get("/api/players", headers=_auth_header(tok_a)).json())


# ==========================================
# 8. PHASE 2: HONESTY, FREE RANKED, TIERS & STRIPE WEBHOOK
# ==========================================
def test_allow_free_beta_defaults_to_false():
    src = (Path(__file__).resolve().parent / "main.py").read_text(encoding="utf-8")
    assert 'os.getenv("ALLOW_FREE_BETA", "false")' in src


def test_ranked_play_and_leaderboards_free_without_purchase(client, monkeypatch):
    monkeypatch.setattr(main, "ALLOW_FREE_BETA", False)
    uid_w, tok_w = _create_guest_player(client, "FreeRankW")
    uid_b, tok_b = _create_guest_player(client, "FreeRankB")

    # Both players immediately have ranked enabled without purchasing anything
    p_w = client.get(f"/api/players/{uid_w}", headers=_auth_header(tok_w)).json()
    p_b = client.get(f"/api/players/{uid_b}", headers=_auth_header(tok_b)).json()
    assert p_w["hasRanked"] is True and p_b["hasRanked"] is True
    assert p_w["tier"] == "free" and p_w["isPremium"] is False

    # Completing a match updates ELO without any paid upgrade
    m_id = client.post(
        "/api/messages",
        headers=_auth_header(tok_w),
        json={"senderId": uid_w, "recipientId": uid_b, "senderName": "FreeRankW", "recipientName": "FreeRankB"},
    ).json()["messageId"]
    client.patch(f"/api/messages/{m_id}", headers=_auth_header(tok_b), json={"status": "accepted"})
    comp = client.patch(
        f"/api/messages/{m_id}",
        headers=_auth_header(tok_w),
        json={"status": "completed", "winnerId": uid_w, "reason": "Checkmate"},
    )
    assert comp.status_code == 200
    assert comp.json()["eloDelta"]["delta"] == 16


def test_tiers_change_only_via_verified_stripe_webhook(client, monkeypatch):
    import hashlib
    import hmac
    import json
    import time

    monkeypatch.setattr(main, "ALLOW_FREE_BETA", False)
    monkeypatch.setattr(main, "STRIPE_WEBHOOK_SECRET", "whsec_test_secret_123")
    monkeypatch.setattr(main, "STRIPE_PRICE_PRO", "price_pro_test")
    monkeypatch.setattr(main, "STRIPE_PRICE_ORGANIZER", "price_org_test")

    uid, tok = _create_guest_player(client, "BillingPlayer")

    # Direct client self-upgrade is rejected with 402 when ALLOW_FREE_BETA=False
    denied = client.post(f"/api/players/{uid}/upgrade", headers=_auth_header(tok), json={"tier": "pro"})
    assert denied.status_code == 402

    # Forged / invalid Stripe signature is rejected with 400
    event_grant = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "client_reference_id": uid,
                "customer": "cus_test_123",
                "subscription": "sub_test_123",
                "metadata": {"user_id": uid, "tier": "organizer"},
            }
        },
    }
    raw_grant = json.dumps(event_grant).encode("utf-8")
    bad_sig = client.post(
        "/api/billing/webhook",
        content=raw_grant,
        headers={"Stripe-Signature": "t=12345,v1=deadbeef", "Content-Type": "application/json"},
    )
    assert bad_sig.status_code == 400
    assert client.get(f"/api/players/{uid}", headers=_auth_header(tok)).json()["tier"] == "free"

    # Valid signed webhook grants organizer tier
    ts = str(int(time.time()))
    sig = hmac.new(b"whsec_test_secret_123", f"{ts}.".encode("utf-8") + raw_grant, hashlib.sha256).hexdigest()
    ok_grant = client.post(
        "/api/billing/webhook",
        content=raw_grant,
        headers={"Stripe-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"},
    )
    assert ok_grant.status_code == 200
    after_grant = client.get(f"/api/players/{uid}", headers=_auth_header(tok)).json()
    assert after_grant["tier"] == "organizer"
    assert after_grant["isPremium"] is True
    assert after_grant["isOrganizer"] is True

    # Valid signed subscription.deleted webhook revokes tier back to free
    event_cancel = {
        "type": "customer.subscription.deleted",
        "data": {"object": {"id": "sub_test_123", "customer": "cus_test_123", "status": "canceled"}},
    }
    raw_cancel = json.dumps(event_cancel).encode("utf-8")
    sig_cancel = hmac.new(b"whsec_test_secret_123", f"{ts}.".encode("utf-8") + raw_cancel, hashlib.sha256).hexdigest()
    ok_cancel = client.post(
        "/api/billing/webhook",
        content=raw_cancel,
        headers={"Stripe-Signature": f"t={ts},v1={sig_cancel}", "Content-Type": "application/json"},
    )
    assert ok_cancel.status_code == 200
    after_cancel = client.get(f"/api/players/{uid}", headers=_auth_header(tok)).json()
    assert after_cancel["tier"] == "free"
    assert after_cancel["isPremium"] is False


# ==========================================
# 9. RETENTION MECHANICS #1 (ELO BOUNDS) & #2 (WS REMATCH)
# ==========================================
def test_elo_delta_includes_old_and_new_ratings(client):
    uid_w, tok_w = _create_guest_player(client, "RankBarW")
    uid_b, tok_b = _create_guest_player(client, "RankBarB")

    m_id = client.post(
        "/api/messages",
        headers=_auth_header(tok_w),
        json={"senderId": uid_w, "recipientId": uid_b, "senderName": "RankBarW", "recipientName": "RankBarB"},
    ).json()["messageId"]
    client.patch(f"/api/messages/{m_id}", headers=_auth_header(tok_b), json={"status": "accepted"})

    with client.websocket_connect(f"/ws/{uid_w}?token={tok_w}") as ws_w:
        comp = client.patch(
            f"/api/messages/{m_id}",
            headers=_auth_header(tok_w),
            json={"status": "completed", "winnerId": uid_w, "reason": "Checkmate"},
        )
        assert comp.status_code == 200
        delta = comp.json()["eloDelta"]
        assert delta["winnerOld"] == 1200
        assert delta["winnerNew"] == 1216
        assert delta["loserOld"] == 1200
        assert delta["loserNew"] == 1184
        assert delta["delta"] == 16

        ws_msg = ws_w.receive_json()
        assert ws_msg["type"] == "MESSAGE_UPDATED"
        assert ws_msg["eloDelta"] == delta


def test_websocket_one_tap_rematch_swaps_colors_and_enforces_expiry_and_blocks(client, monkeypatch):
    main.rematch_offers.clear()
    uid_w, tok_w = _create_guest_player(client, "RematchW")
    uid_b, tok_b = _create_guest_player(client, "RematchB")

    # Complete game 1 where uid_w is White (senderId) and uid_b is Black (recipientId)
    m_id = client.post(
        "/api/messages",
        headers=_auth_header(tok_w),
        json={"senderId": uid_w, "recipientId": uid_b, "senderName": "RematchW", "recipientName": "RematchB"},
    ).json()["messageId"]
    client.patch(f"/api/messages/{m_id}", headers=_auth_header(tok_b), json={"status": "accepted"})
    client.patch(
        f"/api/messages/{m_id}",
        headers=_auth_header(tok_w),
        json={"status": "completed", "winnerId": uid_w, "reason": "Checkmate"},
    )

    # Offer -> Accept swaps colors and dispatches MATCH_FOUND to both players
    with client.websocket_connect(f"/ws/{uid_w}?token={tok_w}") as ws_w:
        with client.websocket_connect(f"/ws/{uid_b}?token={tok_b}") as ws_b:
            ws_w.send_json({"type": "REMATCH_OFFER", "gameId": m_id})
            sent_ack = ws_w.receive_json()
            assert sent_ack["type"] == "REMATCH_SENT"
            assert sent_ack["gameId"] == m_id

            offer_evt = ws_b.receive_json()
            assert offer_evt["type"] == "REMATCH_OFFER"
            assert offer_evt["fromId"] == uid_w
            assert offer_evt["gameId"] == m_id

            ws_b.send_json({"type": "REMATCH_ACCEPT", "gameId": m_id})
            match_w = ws_w.receive_json()
            match_b = ws_b.receive_json()
            assert match_w["type"] == "MATCH_FOUND" and match_w["isRematch"] is True
            assert match_b["type"] == "MATCH_FOUND" and match_b["isRematch"] is True
            assert match_w["messageId"] == match_b["messageId"]
            assert match_w["messageId"] != m_id
            # Colors swapped: former Black (uid_b) is now White, former White (uid_w) is now Black
            assert match_b["color"] == "w"
            assert match_w["color"] == "b"

            # Expired offer is rejected with REMATCH_DECLINE
            game2_id = match_w["messageId"]
            ws_w.send_json({"type": "REMATCH_OFFER", "gameId": game2_id})
            ws_w.receive_json()  # REMATCH_SENT
            ws_b.receive_json()  # REMATCH_OFFER
            main.rematch_offers[game2_id]["expiresAt"] = 0.0
            ws_b.send_json({"type": "REMATCH_ACCEPT", "gameId": game2_id})
            expired_evt = ws_b.receive_json()
            assert expired_evt["type"] == "REMATCH_DECLINE"
            assert "expired" in expired_evt["reason"].lower()

            # Explicit decline notifies peer
            ws_w.send_json({"type": "REMATCH_OFFER", "gameId": game2_id})
            ws_w.receive_json()
            ws_b.receive_json()
            ws_b.send_json({"type": "REMATCH_DECLINE", "gameId": game2_id})
            decline_evt = ws_w.receive_json()
            assert decline_evt["type"] == "REMATCH_DECLINE"

            # Blocked pair is rejected
            assert client.post(f"/api/blocks/{uid_b}", headers=_auth_header(tok_w)).status_code == 200
            ws_w.send_json({"type": "REMATCH_OFFER", "gameId": game2_id})
            blocked_evt = ws_w.receive_json()
            assert blocked_evt["type"] == "REMATCH_DECLINE"


def test_stockfish_static_wasm_and_js_mime_types(client):
    js_res = client.get("/static/stockfish/stockfish-19-lite-single.js")
    assert js_res.status_code == 200
    assert js_res.headers["content-type"].startswith("text/javascript")
    assert len(js_res.content) > 10_000

    wasm_res = client.get("/static/stockfish/stockfish-19-lite-single.wasm")
    assert wasm_res.status_code == 200
    assert wasm_res.headers["content-type"].startswith("application/wasm")
    assert wasm_res.content[:4] == b"\x00asm"

    # Path traversal outside static/ is rejected
    assert client.get("/static/../main.py").status_code == 404
    assert client.get("/static/stockfish/does-not-exist.wasm").status_code == 404


# ==========================================
# 10. FRIENDS HANGOUT, WEBRTC SIGNALING & 3D THEME SHOP
# ==========================================
def test_friends_hangout_link_and_webrtc_signaling_relay(client):
    main.hangout_rooms.clear()
    uid_a, tok_a = _create_guest_player(client, "HostAlice")
    uid_b, tok_b = _create_guest_player(client, "FriendBob")
    uid_c, tok_c = _create_guest_player(client, "StrangerCarl")

    # Fetch Alice's shareable Friend Code
    alice_friends = client.get("/api/friends", headers=_auth_header(tok_a))
    assert alice_friends.status_code == 200
    alice_code = alice_friends.json()["friendCode"]
    assert alice_code.startswith("CC-")

    # Bob sends friend request using Alice's Friend Code -> Alice accepts
    req_res = client.post(
        "/api/friends/request",
        headers=_auth_header(tok_b),
        json={"friendCode": alice_code},
    )
    assert req_res.status_code == 200
    friendship_id = req_res.json()["friendshipId"]

    acc_res = client.post(
        f"/api/friends/{friendship_id}/respond",
        headers=_auth_header(tok_a),
        json={"action": "accept"},
    )
    assert acc_res.status_code == 200

    # Both see each other in accepted friends list
    bob_list = client.get("/api/friends", headers=_auth_header(tok_b)).json()["friends"]
    assert any(f["id"] == uid_a for f in bob_list)

    # Alice creates a shareable Hangout Link and Bob joins -> both receive MATCH_FOUND with isHangout=True
    with client.websocket_connect(f"/ws/{uid_a}?token={tok_a}") as ws_a:
        with client.websocket_connect(f"/ws/{uid_b}?token={tok_b}") as ws_b:
            create_res = client.post("/api/hangout/create", headers=_auth_header(tok_a), json={})
            assert create_res.status_code == 200
            hangout_code = create_res.json()["code"]
            assert f"?hangout={hangout_code}" in create_res.json()["url"]

            join_res = client.post(f"/api/hangout/join/{hangout_code}", headers=_auth_header(tok_b))
            assert join_res.status_code == 200
            join_data = join_res.json()
            assert join_data["isHangout"] is True
            game_id = join_data["messageId"]

            m_a = ws_a.receive_json()
            m_b = ws_b.receive_json()
            assert m_a["type"] == "MATCH_FOUND" and m_a["isHangout"] is True and m_a["color"] == "w"
            assert m_b["type"] == "MATCH_FOUND" and m_b["isHangout"] is True and m_b["color"] == "b"

            # WebRTC offer/answer/ice/leave relay works in private hangout room
            ws_a.send_json({"type": "rtc_offer", "gameId": game_id, "sdp": {"type": "offer", "sdp": "v=0"}})
            relayed_offer = ws_b.receive_json()
            assert relayed_offer["type"] == "rtc_offer"
            assert relayed_offer["fromId"] == uid_a
            assert relayed_offer["sdp"]["type"] == "offer"

            ws_b.send_json({"type": "rtc_answer", "gameId": game_id, "sdp": {"type": "answer", "sdp": "v=0"}})
            relayed_answer = ws_a.receive_json()
            assert relayed_answer["type"] == "rtc_answer" and relayed_answer["fromId"] == uid_b

            ws_a.send_json({"type": "rtc_ice", "gameId": game_id, "candidate": {"candidate": "cand1"}})
            relayed_ice = ws_b.receive_json()
            assert relayed_ice["type"] == "rtc_ice" and relayed_ice["candidate"]["candidate"] == "cand1"

            ws_a.send_json({"type": "rtc_leave", "gameId": game_id})
            relayed_leave = ws_b.receive_json()
            assert relayed_leave["type"] == "rtc_leave" and relayed_leave["fromId"] == uid_a

    # Stranger Carl cannot be directly invited via friendId without being accepted friends
    denied_inv = client.post("/api/hangout/create", headers=_auth_header(tok_a), json={"friendId": uid_c})
    assert denied_inv.status_code == 403


def test_theme_shop_stripe_webhook_unlock_and_room_sync(client, monkeypatch):
    import hashlib
    import hmac
    import json
    import time

    monkeypatch.setattr(main, "ALLOW_FREE_BETA", False)
    monkeypatch.setattr(main, "STRIPE_WEBHOOK_SECRET", "whsec_shop_secret_456")

    uid_host, tok_host = _create_guest_player(client, "ThemeHost")
    uid_guest, tok_guest = _create_guest_player(client, "ThemeGuest")

    # Shop lists all 5 themes with classic_studio unlocked by default
    shop = client.get("/api/shop/themes", headers=_auth_header(tok_host)).json()
    assert len(shop["themes"]) == 5
    assert shop["activeTheme"] == "classic_studio"
    assert "classic_studio" in shop["unlockedThemes"]

    # Equipping a locked paid theme is rejected with 402
    locked = client.post(
        "/api/shop/equip",
        headers=_auth_header(tok_host),
        json={"themeId": "midnight_neon_rooftop"},
    )
    assert locked.status_code == 402

    # Valid signed Stripe webhook fulfills theme purchase and notifies player over WS
    event_theme = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "client_reference_id": uid_host,
                "customer": "cus_theme_99",
                "metadata": {
                    "purchase_type": "theme",
                    "theme_id": "midnight_neon_rooftop",
                    "user_id": uid_host,
                },
            }
        },
    }
    raw_body = json.dumps(event_theme).encode("utf-8")
    ts = str(int(time.time()))
    sig = hmac.new(b"whsec_shop_secret_456", f"{ts}.".encode("utf-8") + raw_body, hashlib.sha256).hexdigest()

    with client.websocket_connect(f"/ws/{uid_host}?token={tok_host}") as ws_host:
        wh = client.post(
            "/api/billing/webhook",
            content=raw_body,
            headers={"Stripe-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"},
        )
        assert wh.status_code == 200
        ws_evt = ws_host.receive_json()
        assert ws_evt["type"] == "THEME_UNLOCKED"
        assert ws_evt["themeId"] == "midnight_neon_rooftop"

    # Host equips unlocked theme while in an active Hangout room -> guest receives ROOM_THEME_UPDATE
    with client.websocket_connect(f"/ws/{uid_guest}?token={tok_guest}") as ws_guest:
        create_res = client.post("/api/hangout/create", headers=_auth_header(tok_host), json={})
        code = create_res.json()["code"]
        join_res = client.post(f"/api/hangout/join/{code}", headers=_auth_header(tok_guest))
        assert join_res.json()["roomTheme"] == "midnight_neon_rooftop"
        ws_guest.receive_json()  # MATCH_FOUND

        # Switch back to classic_studio -> guest receives live ROOM_THEME_UPDATE
        eq = client.post(
            "/api/shop/equip",
            headers=_auth_header(tok_host),
            json={"themeId": "classic_studio"},
        )
        assert eq.status_code == 200
        theme_sync = ws_guest.receive_json()
        assert theme_sync["type"] == "ROOM_THEME_UPDATE"
        assert theme_sync["themeId"] == "classic_studio"



