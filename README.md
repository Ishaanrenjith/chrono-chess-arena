# Chrono Chess — 3D Multiplayer Chess & Local Radar

Chrono Chess is a real-time 3D multiplayer chess web application built with **Three.js**, **chess.js**, **Leaflet**, and a **FastAPI + WebSocket + SQLAlchemy** backend.

## Features
- **High-FPS 3D Arena**: OrbitControls with damping, cached PMREM HDRI environment maps, on-demand `2048x2048` `PCFSoftShadowMap` shadows, warm ivory/obsidian chess pieces with contact shadows, procedural board textures, pawn promotion modal, and built-in minimax AI worker.
- **Local Radar & Matchmaking**: Real-time WebSocket GPS radar with clickable Leaflet map pins, Casual/Ranked modes, zero-sum ELO updates, and live in-game chat + Quick Chat.
- **Security & Admin Command Center**: Firebase RS256 ID token + signed guest HS256 JWT authentication, IP-based sliding-window rate limiting, XSS-escaped `/admin` dashboard, and fail-fast production environment validation.

---

## Local Development

1. **Create a virtual environment and install dependencies:**
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .\.venv\Scripts\Activate.ps1
   # macOS / Linux:
   source .venv/bin/activate

   pip install -r requirements.txt
   ```

2. **Run the server (defaults to local SQLite `localchess.db`):**
   ```bash
   python main.py
   ```
   Open `http://127.0.0.1:8000` in your browser. The Admin Command Center is at `http://127.0.0.1:8000/admin` (if `ADMIN_PASS` is unset in dev, a temporary password is printed to the terminal on startup).

3. **Run the test suite:**
   ```bash
   pytest -v
   ```

---

## Production VPS Deployment (Docker + PostgreSQL + Caddy SSL)

### Prerequisites
- A Linux VPS (Ubuntu/Debian recommended) with **Docker** and **Docker Compose** installed.
- A domain name (e.g., `play.yourdomain.com`) with an **A record** pointing to your VPS public IP.
- Firewall ports **80** and **443** open (`ufw allow 80/tcp && ufw allow 443/tcp && ufw allow 443/udp`).

### Step-by-Step Launch

1. **Copy the project to your VPS and enter the directory:**
   ```bash
   git clone <your-repo-url> chrono-chess
   cd chrono-chess
   ```

2. **Create and configure `.env`:**
   ```bash
   cp .env.example .env
   nano .env
   ```
   Set the required production values:
   - `ENV=production`
   - `DOMAIN=play.yourdomain.com`
   - `CORS_ORIGINS=https://play.yourdomain.com`
   - `SECRET_KEY` — generate with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`
   - `ADMIN_PASS` — strong password for `/admin`
   - `POSTGRES_PASSWORD` — strong password for PostgreSQL
   - `DATABASE_URL=postgresql://chronochess:<POSTGRES_PASSWORD>@db:5432/chronochess`

3. **Authorize your domain in Firebase Console (if using Google/Email login):**
   - Go to **Firebase Console → Authentication → Settings → Authorized domains** and add `play.yourdomain.com`.

4. **Build and launch the stack:**
   ```bash
   docker compose up -d --build
   ```
   Caddy will automatically provision a Let's Encrypt TLS certificate for `https://<DOMAIN>` and proxy both HTTPS and `wss://` WebSocket traffic to the FastAPI app.

5. **Verify health & logs:**
   ```bash
   docker compose ps
   docker compose logs -f app caddy
   curl https://play.yourdomain.com/api/health
   ```

### Operations & Maintenance
- **Update & redeploy:**
  ```bash
  git pull && docker compose up -d --build
  ```
- **Database backup:**
  ```bash
  docker compose exec db pg_dump -U chronochess chronochess > backup_$(date +%F).sql
  ```
- **Stop stack (preserving database volume):**
  ```bash
  docker compose down
  ```
