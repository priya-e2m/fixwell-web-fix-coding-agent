import asyncio
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
from threading import Lock
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, inspect, or_, select, text
from sqlalchemy.orm import Session
import jwt

from .agent import process_queue_job
from .config import (COOKIE_SAMESITE, COOKIE_SECURE, FRONTEND_URL, GITHUB_CALLBACK_URL, GITHUB_SETUP_URL, GITHUB_APP_CLIENT_ID,
                     GITHUB_APP_CLIENT_SECRET, GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY, GITHUB_APP_SLUG, GITHUB_WEBHOOK_SECRET,
                     GEMINI_API_KEY, GEMINI_MODEL, LLM_API_KEY, LLM_FALLBACK, LLM_MODEL, LLM_PROVIDER,
                     fallback_providers_configured,
                     SESSION_DAYS, SANDBOX_PROVIDER, RUN_WORKER, JWT_SECRET, JWT_ISSUER,
                     AUTH_RATE_LIMIT_PER_MINUTE)
from .db import Base, SessionLocal, engine
from .models import (GithubInstallation, GithubSetupPreference, OAuthState, PullRequest,
                     QueueJob, Repository, Run, Step, Ticket, TicketMessage, User, UserPreferences,
                     UserSession, now_utc)
from .schemas import (LoginCreate, PasswordChange, ProfileUpdate, ReplyCreate,
                      RepositoryAdd, RepositoryUpdate, SignupCreate, TicketCreate,
                      AgentPreferencesUpdate)

app = FastAPI(title="Fixwell API", version="0.2.0")
worker_task = None
COOKIE_NAME = "fixwell_session"
CSRF_EXEMPT_PATHS = {"/api/github/webhook"}
_rate_lock = Lock()
_rate_buckets: dict[str, tuple[float, int]] = {}


def request_origin(value: str | None) -> tuple[str, str, int | None] | None:
    if not value:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            return None
        port = parsed.port
        if port is None:
            port = 443 if parsed.scheme == "https" else 80
        return parsed.scheme.lower(), parsed.hostname.lower(), port
    except ValueError:
        return None


@app.middleware("http")
async def protect_state_changing_requests(request: Request, call_next):
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.url.path not in CSRF_EXEMPT_PATHS:
        supplied_origin = request.headers.get("origin")
        if not supplied_origin:
            referer = request.headers.get("referer")
            if referer:
                try:
                    referer_parts = urlsplit(referer)
                    if referer_parts.scheme and referer_parts.netloc:
                        supplied_origin = f"{referer_parts.scheme}://{referer_parts.netloc}"
                except ValueError:
                    supplied_origin = None
        actual = request_origin(supplied_origin)
        if FRONTEND_URL.strip():
            allowed = {request_origin(FRONTEND_URL)}
        else:
            host = request.headers.get("host", "")
            forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip()
            scheme = forwarded_proto or request.url.scheme
            allowed = {request_origin(f"{scheme}://{host}")}
        allowed.discard(None)
        if actual is None or actual not in allowed:
            return JSONResponse(status_code=403, content={"detail": "Request origin could not be verified. Reload the page and try again."})
    return await call_next(request)


def consume_rate_limit(key: str, limit: int):
    now = time.monotonic()
    with _rate_lock:
        start, count = _rate_buckets.get(key, (now, 0))
        if now - start >= 60:
            start, count = now, 0
        if count >= limit:
            retry_after = max(1, math.ceil(60 - (now - start)))
            raise HTTPException(status_code=429, detail="Rate limit reached.", headers={"Retry-After": str(retry_after)})
        _rate_buckets[key] = (start, count + 1)
        if len(_rate_buckets) > 5000:
            for bucket, (bucket_start, _) in list(_rate_buckets.items()):
                if now - bucket_start >= 60:
                    _rate_buckets.pop(bucket, None)


def client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").strip()
    if forwarded:
        # Render/Railway append the peer address at the end of the proxy chain.
        return forwarded.rsplit(",", 1)[-1].strip()
    return request.client.host if request.client else "unknown"

def hash_text(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 310_000).hex()
    return f"pbkdf2_sha256$310000${salt}${digest}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        _, rounds, salt, expected = encoded.split("$", 3)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds)).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def user_json(user: User, installation: GithubInstallation | None = None):
    return {"id": user.id, "name": user.name, "email": user.email,
            "githubConnected": installation is not None,
            "githubAccount": installation.account_login if installation else None}


def github_private_key_configured() -> bool:
    key = GITHUB_APP_PRIVATE_KEY.strip()
    if not key:
        return False
    lines = key.splitlines()
    return len(lines) >= 3 and lines[0].startswith("-----BEGIN ") and lines[0].endswith("PRIVATE KEY-----") and lines[-1].startswith("-----END ") and lines[-1].endswith("PRIVATE KEY-----")


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def require_user(request: Request, db: Session = Depends(get_db)) -> User:
    raw = request.cookies.get(COOKIE_NAME)
    if not raw:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    try:
        claims = jwt.decode(raw, JWT_SECRET, algorithms=["HS256"], issuer=JWT_ISSUER, options={"require": ["sub", "jti", "exp", "iss"]})
        user_id = int(claims["sub"])
        session_hash = hash_text(str(claims["jti"]))
    except (jwt.PyJWTError, TypeError, ValueError, KeyError):
        raise HTTPException(status_code=401, detail="Your session expired. Sign in again.")
    session = db.scalar(select(UserSession).where(UserSession.token_hash == session_hash, UserSession.user_id == user_id, UserSession.expires_at > now_utc()))
    user = db.get(User, session.user_id) if session else None
    if not user:
        raise HTTPException(status_code=401, detail="Your session expired. Sign in again.")
    preference = db.get(UserPreferences, user.id)
    consume_rate_limit(f"user:{user.id}", preference.requests_per_minute if preference else 60)
    return user


def set_session(response: Response, db: Session, user: User):
    if not JWT_SECRET:
        raise HTTPException(status_code=503, detail="Set JWT_SECRET on the API service before signing in.")
    preference = db.get(UserPreferences, user.id)
    session_days = preference.session_days if preference else SESSION_DAYS
    expires = now_utc() + timedelta(days=session_days)
    jti = secrets.token_urlsafe(32)
    raw = jwt.encode({"sub": str(user.id), "jti": jti, "iat": now_utc(), "exp": expires, "iss": JWT_ISSUER}, JWT_SECRET, algorithm="HS256")
    db.add(UserSession(user_id=user.id, token_hash=hash_text(jti), expires_at=expires))
    response.set_cookie(COOKIE_NAME, raw, max_age=session_days * 86400, httponly=True,
                        secure=COOKIE_SECURE, samesite=COOKIE_SAMESITE, path="/")


def migrate_and_seed():
    Base.metadata.create_all(engine)
    tables = set(inspect(engine).get_table_names())
    columns_by_table = {table: {column["name"] for column in inspect(engine).get_columns(table)} for table in tables}
    with engine.begin() as connection:
        for table in ("tickets", "repositories", "runs"):
            cols = columns_by_table.get(table, set())
            if table == "repositories" and table in tables and "is_available" not in cols:
                connection.execute(text("ALTER TABLE repositories ADD COLUMN is_available BOOLEAN NOT NULL DEFAULT TRUE"))
            if table == "repositories" and table in tables and "github_repo_id" not in cols:
                connection.execute(text("ALTER TABLE repositories ADD COLUMN github_repo_id BIGINT"))
            if table == "tickets" and table in tables and "repository_id" not in cols:
                connection.execute(text("ALTER TABLE tickets ADD COLUMN repository_id INTEGER REFERENCES repositories(id)"))
            if table == "runs" and table in tables and "repository_id" not in cols:
                connection.execute(text("ALTER TABLE runs ADD COLUMN repository_id INTEGER REFERENCES repositories(id)"))
            if table == "runs" and table in tables and "workspace_snapshot" not in cols:
                connection.execute(text("ALTER TABLE runs ADD COLUMN workspace_snapshot TEXT NOT NULL DEFAULT '{}'"))
            if table == "runs" and table in tables and "workspace_snapshot_updated_at" not in cols:
                timestamp_type = "TIMESTAMP WITH TIME ZONE" if engine.dialect.name == "postgresql" else "DATETIME"
                connection.execute(text(f"ALTER TABLE runs ADD COLUMN workspace_snapshot_updated_at {timestamp_type}"))
            if table in tables and "user_id" not in cols:
                if table == "runs":
                    continue
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER REFERENCES users(id)"))
        if "tickets" in tables and "repo" in columns_by_table.get("tickets", set()):
            connection.execute(text("UPDATE tickets SET repository_id = (SELECT id FROM repositories WHERE name=tickets.repo) WHERE repository_id IS NULL"))
            if engine.dialect.name == "postgresql":
                connection.execute(text("ALTER TABLE tickets DROP COLUMN IF EXISTS repo"))
        if "runs" in tables:
            connection.execute(text("UPDATE runs SET repository_id=(SELECT repository_id FROM tickets WHERE tickets.id=runs.ticket_id) WHERE repository_id IS NULL"))
        if engine.dialect.name == "postgresql" and "repositories" in tables:
            connection.execute(text("ALTER TABLE repositories DROP CONSTRAINT IF EXISTS repositories_name_key"))
            # Older schemas created a globally unique index for Repository.name.
            # Repository names are only unique within one user's account.
            connection.execute(text("DROP INDEX IF EXISTS ix_repositories_name"))
            connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_repositories_user_name ON repositories (user_id, name)"))
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_repositories_name ON repositories (name)"))
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_tickets_user_id ON tickets (user_id)"))
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_repositories_user_id ON repositories (user_id)"))
    with SessionLocal() as db:
        # Remove records created by the retired local demo repositories. Other
        # GitHub repositories and their ticket history are left untouched.
        demo_repo_ids = list(db.scalars(select(Repository.id).where(
            Repository.local_path.in_(("marketing-site", "storefront"))
        )))
        if demo_repo_ids:
            demo_ticket_ids = list(db.scalars(select(Ticket.id).where(Ticket.repository_id.in_(demo_repo_ids))))
            if demo_ticket_ids:
                demo_run_ids = list(db.scalars(select(Run.id).where(Run.ticket_id.in_(demo_ticket_ids))))
                if demo_run_ids:
                    db.query(Step).filter(Step.run_id.in_(demo_run_ids)).delete(synchronize_session=False)
                    db.query(Run).filter(Run.id.in_(demo_run_ids)).delete(synchronize_session=False)
                db.query(QueueJob).filter(QueueJob.ticket_id.in_(demo_ticket_ids)).delete(synchronize_session=False)
                db.query(PullRequest).filter(PullRequest.ticket_id.in_(demo_ticket_ids)).delete(synchronize_session=False)
                db.query(Ticket).filter(Ticket.id.in_(demo_ticket_ids)).delete(synchronize_session=False)
            db.query(Repository).filter(Repository.id.in_(demo_repo_ids)).delete(synchronize_session=False)
        db.commit()


def install_repository_lock():
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(text("""CREATE OR REPLACE FUNCTION protect_ticket_repository_after_run() RETURNS trigger AS $$ BEGIN IF NEW.repository_id IS DISTINCT FROM OLD.repository_id AND EXISTS (SELECT 1 FROM runs WHERE ticket_id=OLD.id) THEN RAISE EXCEPTION 'ticket repository cannot change after a run starts'; END IF; RETURN NEW; END; $$ LANGUAGE plpgsql"""))
            connection.execute(text("DROP TRIGGER IF EXISTS tickets_repository_immutable_after_run ON tickets"))
            connection.execute(text("CREATE TRIGGER tickets_repository_immutable_after_run BEFORE UPDATE OF repository_id ON tickets FOR EACH ROW EXECUTE FUNCTION protect_ticket_repository_after_run()"))


def claim_next_job():
    with SessionLocal() as db:
        job = db.scalar(select(QueueJob).where(QueueJob.claimed.is_(False)).order_by(QueueJob.queued_at).with_for_update(skip_locked=True).limit(1))
        if not job: return None
        job.claimed = True
        ticket = db.get(Ticket, job.ticket_id)
        if not ticket: db.commit(); return None
        ticket.status = "Running"
        previous = db.scalar(select(Run).where(Run.ticket_id == ticket.id).order_by(Run.id.desc()).limit(1))
        resumable = previous if previous and previous.status in {"Failed", "Needs input"} else None
        snapshot = resumable.workspace_snapshot if resumable else "{}"
        try:
            parsed_snapshot = json.loads(snapshot or "{}")
            has_saved_changes = isinstance(parsed_snapshot, dict) and bool(parsed_snapshot)
        except (TypeError, json.JSONDecodeError):
            has_saved_changes = False
        run = Run(ticket_id=ticket.id, repository_id=ticket.repository_id, status="Running",
                  attempt=resumable.attempt if resumable and has_saved_changes else 0,
                  files_changed=resumable.files_changed if resumable and has_saved_changes else "[]",
                  workspace_snapshot=snapshot if has_saved_changes else "{}")
        db.add(run); db.flush(); result = run.id; db.commit(); return result


def recover_interrupted_runs():
    """Make runs left active by a worker restart visible and retryable."""
    with SessionLocal() as db:
        active_runs = db.scalars(select(Run).where(Run.status == "Running")).all()
        if not active_runs:
            return 0
        recovered = 0
        finished = now_utc()
        for run in active_runs:
            ticket = db.get(Ticket, run.ticket_id)
            run.status = "Failed"
            run.error = "The worker restarted before this run finished. Retry the ticket to start a fresh run."
            run.finished_at = finished
            if ticket and ticket.status == "Running":
                ticket.status = "Failed"
            recovered += 1
        db.commit()
        return recovered


async def queue_worker():
    recover_interrupted_runs()
    while True:
        try:
            run_id = claim_next_job()
            if run_id: await process_queue_job(run_id)
            else: await asyncio.sleep(0.75)
        except asyncio.CancelledError: break
        except Exception: await asyncio.sleep(1.5)


@app.on_event("startup")
async def startup():
    global worker_task
    migrate_and_seed(); install_repository_lock()
    if RUN_WORKER:
        worker_task = asyncio.create_task(queue_worker())


@app.on_event("shutdown")
async def shutdown():
    if worker_task:
        worker_task.cancel()
        try: await worker_task
        except asyncio.CancelledError: pass


def elapsed_label(created_at: datetime) -> str:
    if created_at.tzinfo is None: created_at = created_at.replace(tzinfo=timezone.utc)
    seconds = max(0, int((now_utc() - created_at).total_seconds()))
    return "Just now" if seconds < 60 else f"{seconds // 60} min ago" if seconds < 3600 else f"{seconds // 3600} hr ago"


def ticket_json(ticket: Ticket):
    run = max(ticket.runs, key=lambda item: item.id, default=None); pr = ticket.pull_request
    steps = [{"label": s.tool, "detail": s.action, "duration": f"{s.duration_ms / 1000:.1f}s" if s.duration_ms else "—", "status": s.status} for s in run.steps] if run else []
    try: files = json.loads(run.files_changed) if run else []
    except Exception: files = []
    messages = [{"role": message.role, "content": message.content, "createdAt": message.created_at.isoformat() if message.created_at else None}
                for message in ticket.messages]
    if not messages:
        if ticket.answer:
            messages.append({"role": "user", "content": ticket.answer, "createdAt": None})
        if ticket.question:
            messages.append({"role": "agent", "content": ticket.question, "createdAt": None})
    return {"id": ticket.code, "title": ticket.title, "repo": ticket.repository.name if ticket.repository else "Repository unavailable",
            "repoId": ticket.repository_id, "repoUrl": ticket.repository.github_url if ticket.repository else None,
            "status": ticket.status, "time": elapsed_label(ticket.created_at), "group": "Today", "description": ticket.description,
            "branch": ticket.branch or f"fixwell/{ticket.code.lower()}", "files": files, "tests": run.tests_result if run else "Not run",
            "buildStatus": run.build_result if run else "Not run", "tokens": f"{run.tokens:,}" if run else "0",
            "cost": f"${float(run.cost_usd or 0):.4f}" if run else "$0.0000", "asker": ticket.question, "prUrl": pr.url if pr else None,
            "steps": steps, "runId": run.id if run else None, "error": run.error if run else None, "messages": messages}


def owned_ticket(db: Session, user: User, code: str):
    ticket = db.scalar(select(Ticket).where(Ticket.code == code, Ticket.user_id == user.id))
    if not ticket: raise HTTPException(status_code=404, detail="Ticket not found")
    return ticket


def enqueue(db: Session, ticket: Ticket):
    ticket.status = "Queued"; db.add(QueueJob(ticket_id=ticket.id)); db.commit()


@app.get("/health")
def health(): return {"ok": True, "provider": LLM_PROVIDER, "model": LLM_MODEL,
                      "model_configured": bool(LLM_API_KEY and LLM_MODEL),
                      "fallback_configured": fallback_providers_configured(),
                      "github_configured": bool(GITHUB_APP_ID and GITHUB_APP_SLUG and GITHUB_APP_CLIENT_ID and GITHUB_APP_CLIENT_SECRET and github_private_key_configured() and GITHUB_SETUP_URL and GITHUB_CALLBACK_URL)}


@app.get("/api/status")
def api_status(user: User = Depends(require_user)):
    return {"provider": LLM_PROVIDER, "model": LLM_MODEL,
            "modelConfigured": bool(LLM_API_KEY and LLM_MODEL),
            "fallbackConfigured": fallback_providers_configured(),
            "githubConfigured": bool(GITHUB_APP_ID and GITHUB_APP_SLUG and GITHUB_APP_CLIENT_ID and GITHUB_APP_CLIENT_SECRET and github_private_key_configured() and GITHUB_SETUP_URL and GITHUB_CALLBACK_URL),
            "sandboxProvider": SANDBOX_PROVIDER, "authMode": "jwt+database-session",
            "jwtConfigured": bool(JWT_SECRET)}


@app.post("/api/auth/signup", status_code=201)
def signup(payload: SignupCreate, request: Request, response: Response, db: Session = Depends(get_db)):
    consume_rate_limit(f"auth:{client_key(request)}", AUTH_RATE_LIMIT_PER_MINUTE)
    email = payload.email.strip().lower()
    if db.scalar(select(User).where(func.lower(User.email) == email)): raise HTTPException(status_code=409, detail="An account with this email already exists.")
    user = User(name=payload.name.strip(), email=email, password_hash=hash_password(payload.password)); db.add(user); db.flush()
    db.commit(); set_session(response, db, user); db.commit()
    return user_json(user)


@app.post("/api/auth/login")
def login(payload: LoginCreate, request: Request, response: Response, db: Session = Depends(get_db)):
    consume_rate_limit(f"auth:{client_key(request)}", AUTH_RATE_LIMIT_PER_MINUTE)
    user = db.scalar(select(User).where(func.lower(User.email) == payload.email.strip().lower()))
    if not user or not verify_password(payload.password, user.password_hash): raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    set_session(response, db, user); db.commit()
    install = db.scalar(select(GithubInstallation).where(GithubInstallation.user_id == user.id))
    return user_json(user, install)


@app.post("/api/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    raw = request.cookies.get(COOKIE_NAME)
    if raw:
        try:
            claims = jwt.decode(raw, JWT_SECRET, algorithms=["HS256"], issuer=JWT_ISSUER, options={"require": ["jti"]})
            db.query(UserSession).filter(UserSession.token_hash == hash_text(str(claims["jti"]))).delete()
            db.commit()
        except jwt.PyJWTError:
            pass
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=COOKIE_SECURE, samesite=COOKIE_SAMESITE)
    return {"ok": True}


@app.post("/api/auth/logout-all")
def logout_all_devices(response: Response, user: User = Depends(require_user), db: Session = Depends(get_db)):
    revoked = db.query(UserSession).filter(UserSession.user_id == user.id).delete(synchronize_session=False)
    db.commit()
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=COOKIE_SECURE, samesite=COOKIE_SAMESITE)
    return {"ok": True, "revokedSessions": revoked}


@app.get("/api/auth/me")
def me(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return user_json(user, db.scalar(select(GithubInstallation).where(GithubInstallation.user_id == user.id)))


@app.get("/api/auth/session")
def auth_session(request: Request, db: Session = Depends(get_db)):
    raw = request.cookies.get(COOKIE_NAME)
    if not raw:
        return {"authenticated": False, "sessionExpired": False}
    try:
        claims = jwt.decode(raw, JWT_SECRET, algorithms=["HS256"], issuer=JWT_ISSUER,
                            options={"require": ["sub", "jti", "exp", "iss"]})
        user_id = int(claims["sub"])
        session = db.scalar(select(UserSession).where(
            UserSession.token_hash == hash_text(str(claims["jti"])),
            UserSession.user_id == user_id,
            UserSession.expires_at > now_utc(),
        ))
    except (jwt.PyJWTError, TypeError, ValueError, KeyError):
        session = None
        user_id = None
    user = db.get(User, user_id) if session and user_id else None
    if not user:
        return {"authenticated": False, "sessionExpired": True}
    return {"authenticated": True, "sessionExpired": False,
            "user": user_json(user, db.scalar(select(GithubInstallation).where(GithubInstallation.user_id == user.id)))}


def user_preferences_json(db: Session, user: User):
    preference = db.get(UserPreferences, user.id)
    if not preference:
        preference = UserPreferences(user_id=user.id, max_fix_attempts=3, requests_per_minute=60)
        db.add(preference); db.commit(); db.refresh(preference)
    return {"maxFixAttempts": preference.max_fix_attempts}


@app.get("/api/agent-rules")
def get_agent_rules(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return user_preferences_json(db, user)


@app.patch("/api/agent-rules")
def update_agent_rules(payload: AgentPreferencesUpdate, user: User = Depends(require_user), db: Session = Depends(get_db)):
    preference = db.get(UserPreferences, user.id)
    if not preference:
        preference = UserPreferences(user_id=user.id)
        db.add(preference)
    preference.max_fix_attempts = payload.max_fix_attempts
    db.commit()
    return user_preferences_json(db, user)


@app.patch("/api/profile")
def update_profile(payload: ProfileUpdate, user: User = Depends(require_user), db: Session = Depends(get_db)):
    user.name = payload.name.strip(); db.commit()
    return user_json(user, db.scalar(select(GithubInstallation).where(GithubInstallation.user_id == user.id)))


@app.post("/api/profile/password")
def change_password(payload: PasswordChange, response: Response, user: User = Depends(require_user), db: Session = Depends(get_db)):
    if not verify_password(payload.current_password, user.password_hash): raise HTTPException(status_code=400, detail="Current password is incorrect.")
    user.password_hash = hash_password(payload.new_password)
    db.query(UserSession).filter(UserSession.user_id == user.id).delete(); db.commit()
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=COOKIE_SECURE, samesite=COOKIE_SAMESITE)
    return {"ok": True}


@app.get("/api/dashboard")
def dashboard(user: User = Depends(require_user), db: Session = Depends(get_db)):
    tickets = db.scalars(select(Ticket).where(Ticket.user_id == user.id).order_by(Ticket.created_at.desc())).all()
    repos = db.scalars(select(Repository).where(Repository.user_id == user.id, Repository.is_available.is_(True)).order_by(Repository.name)).all()
    return {"counts": {"total": len(tickets), "queued": sum(t.status == "Queued" for t in tickets), "running": sum(t.status == "Running" for t in tickets), "needsInput": sum(t.status == "Needs input" for t in tickets), "pullRequests": sum(t.status == "PR opened" for t in tickets), "failed": sum(t.status == "Failed" for t in tickets)},
            "recentTickets": [ticket_json(t) for t in tickets[:8]], "repositories": [repository_json(r) for r in repos]}


def utc_datetime(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


@app.get("/api/usage")
def usage_performance(user: User = Depends(require_user), db: Session = Depends(get_db)):
    now = now_utc()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    runs = db.scalars(select(Run).join(Ticket, Ticket.id == Run.ticket_id).where(Ticket.user_id == user.id)).all()
    steps = db.scalars(select(Step).join(Run, Run.id == Step.run_id).join(Ticket, Ticket.id == Run.ticket_id).where(Ticket.user_id == user.id)).all()
    pull_requests = db.execute(select(PullRequest, Ticket, Repository)
                               .join(Ticket, Ticket.id == PullRequest.ticket_id)
                               .outerjoin(Repository, Repository.id == Ticket.repository_id)
                               .where(Ticket.user_id == user.id)
                               .order_by(PullRequest.created_at.desc(), PullRequest.id.desc())).all()
    today_steps = [step for step in steps if (utc_datetime(step.created_at) or now) >= today_start]

    def totals(items):
        if not items:
            return {"costUsd": None, "tokens": None}
        return {"costUsd": round(sum(float(step.cost_usd or 0) for step in items), 8),
                "tokens": sum(int(step.tokens or 0) for step in items)}

    finished = [run for run in runs if run.status in {"PR opened", "Failed"} and run.finished_at]
    successful = sum(run.status == "PR opened" for run in finished)
    durations = []
    pr_durations = []
    for run in finished:
        started_at, finished_at = utc_datetime(run.created_at), utc_datetime(run.finished_at)
        if started_at and finished_at and finished_at >= started_at:
            duration = (finished_at - started_at).total_seconds()
            durations.append(duration)
            if run.status == "PR opened":
                pr_durations.append(duration)

    reasons = {
        "Build failed": sum((run.build_result or "").lower() == "failed" for run in runs),
        "Tests failed": sum((run.tests_result or "").lower() == "failed" for run in runs),
        "Model error": sum(run.status == "Failed" and (run.build_result or "").lower() != "failed" and (run.tests_result or "").lower() != "failed" and any(term in (run.error or "").lower() for term in ("model", "provider", "429", "llm", "gemini", "openrouter")) for run in runs),
    }
    failure_reasons = [{"reason": label, "count": count} for label, count in sorted(reasons.items(), key=lambda item: (-item[1], item[0])) if count]
    model_step = next((step for step in sorted(steps, key=lambda item: item.id, reverse=True)
                       if step.tool == "agent_decision" and " selected the next tool" in step.action), None)
    model_used = model_step.action.split(" selected the next tool", 1)[0] if model_step else None
    fallback_takeovers = sum(step.tool == "provider_switch" for step in steps)
    return {
        "hasData": bool(runs or steps),
        "today": totals(today_steps),
        "successRatePercent": round(successful / len(finished) * 100, 1) if finished else None,
        "successfulRuns": successful,
        "finishedRuns": len(finished),
        "averageDurationSeconds": round(sum(durations) / len(durations), 1) if durations else None,
        "averageFixToPrSeconds": round(sum(pr_durations) / len(pr_durations), 1) if pr_durations else None,
        "topFailureReasons": failure_reasons,
        "modelUsed": model_used,
        "fallbackTakeovers": fallback_takeovers if steps else None,
        "pullRequests": [{"number": pr.number, "title": pr.title, "url": pr.url,
                          "createdAt": utc_datetime(pr.created_at).isoformat() if pr.created_at else None,
                          "ticketCode": ticket.code, "ticketTitle": ticket.title,
                          "repository": repository.name if repository else "Not available"}
                         for pr, ticket, repository in pull_requests],
    }


def repository_json(repo: Repository):
    return {"id": repo.id, "name": repo.name, "githubUrl": repo.github_url, "defaultBranch": repo.default_branch,
            "buildCommand": repo.build_command, "testCommand": repo.test_command, "isAvailable": repo.is_available}


@app.get("/api/repositories")
def list_repositories(user: User = Depends(require_user), db: Session = Depends(get_db)):
    repos = db.scalars(select(Repository).where(Repository.user_id == user.id, Repository.is_available.is_(True)).order_by(Repository.name)).all()
    return [repository_json(repo) for repo in repos]


@app.patch("/api/repositories/{repo_id}")
def update_repository(repo_id: int, payload: RepositoryUpdate, user: User = Depends(require_user), db: Session = Depends(get_db)):
    repo = db.scalar(select(Repository).where(Repository.id == repo_id, Repository.user_id == user.id))
    if not repo or not repo.is_available: raise HTTPException(status_code=404, detail="Repository not found or no longer allowed by GitHub.")
    repo.default_branch = payload.default_branch.strip(); repo.build_command = payload.build_command.strip(); repo.test_command = payload.test_command.strip(); db.commit()
    return repository_json(repo)


def installation_settings_url(installation: GithubInstallation) -> str:
    if installation.account_type.lower() == "organization":
        return f"https://github.com/organizations/{installation.account_login}/settings/installations/{installation.installation_id}"
    return f"https://github.com/settings/installations/{installation.installation_id}"


@app.post("/api/repositories/add", status_code=201)
async def add_repository(payload: RepositoryAdd, user: User = Depends(require_user), db: Session = Depends(get_db)):
    raw_url = payload.github_url.strip()
    match = re.fullmatch(r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?", raw_url, re.IGNORECASE)
    if not match:
        raise HTTPException(status_code=422, detail="Enter a GitHub URL in the form https://github.com/owner/repo, optionally ending in .git.")
    owner, repo_name = match.groups()
    installation = db.scalar(select(GithubInstallation).where(GithubInstallation.user_id == user.id))
    if not installation:
        raise HTTPException(status_code=409, detail="Connect your GitHub App installation first, then add the repository.")

    try:
        token = await installation_token(installation.installation_id)
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"https://api.github.com/repos/{owner}/{repo_name}",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
            )
    except Exception as error:
        raise HTTPException(status_code=502, detail=f"Could not check this repository with your GitHub installation: {error}")

    if response.status_code in {403, 404} and response.headers.get("X-RateLimit-Remaining") != "0":
        return {"allowed": False, "message": "Give access on GitHub, then retry adding this repository.", "manageUrl": installation_settings_url(installation)}
    if response.status_code == 403:
        raise HTTPException(status_code=502, detail="GitHub rate limit reached while checking repository access. Try again shortly.")
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="GitHub could not find this repository.")
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        raise HTTPException(status_code=502, detail=f"GitHub repository check failed ({error.response.status_code}).")

    data = response.json()
    canonical_url = str(data.get("html_url", f"https://github.com/{owner}/{repo_name}")).rstrip("/")
    full_name = str(data.get("full_name", f"{owner}/{repo_name}"))
    repo_id = int(data["id"])
    existing = db.scalar(select(Repository).where(
        Repository.user_id == user.id,
        or_(Repository.github_repo_id == repo_id, func.lower(Repository.github_url) == canonical_url.casefold(), func.lower(Repository.name) == full_name.casefold()),
    ))
    if existing and existing.is_available:
        return {"allowed": True, "alreadyExists": True, "message": "This repository is already added.", "repository": repository_json(existing)}
    repository = existing or Repository(user_id=user.id, name=full_name, github_url=canonical_url, local_path=None)
    repository.name = full_name
    repository.github_url = canonical_url
    repository.github_repo_id = repo_id
    repository.default_branch = str(data.get("default_branch") or "main")
    repository.local_path = None
    repository.is_available = True
    if not existing:
        repository.build_command = "npm run build"
        repository.test_command = "npm test"
        db.add(repository)
    db.commit()
    db.refresh(repository)
    return {"allowed": True, "alreadyExists": False, "message": "Repository added. Set its build and test commands below.", "repository": repository_json(repository)}


def github_ready():
    if not (GITHUB_APP_ID and GITHUB_APP_SLUG and GITHUB_APP_CLIENT_ID and GITHUB_APP_CLIENT_SECRET):
        raise HTTPException(status_code=503, detail="GitHub setup is temporarily unavailable. Please try again later or contact your workspace administrator.")
    if not github_private_key_configured():
        raise HTTPException(status_code=503, detail="GitHub setup is temporarily unavailable. Please try again later or contact your workspace administrator.")


@app.get("/api/github/connect")
def github_connect(user: User = Depends(require_user), db: Session = Depends(get_db)):
    github_ready(); state = secrets.token_urlsafe(32)
    if not GITHUB_SETUP_URL or not GITHUB_CALLBACK_URL or not FRONTEND_URL:
        raise HTTPException(status_code=503, detail="Set GITHUB_SETUP_URL, GITHUB_CALLBACK_URL, and FRONTEND_URL in .env.")
    preference = db.get(GithubSetupPreference, user.id)
    if not preference:
        preference = GithubSetupPreference(user_id=user.id)
        db.add(preference)
    preference.organization_pending = False
    preference.skipped = False
    db.add(OAuthState(state_hash=hash_text(state), user_id=user.id, expires_at=now_utc()+timedelta(minutes=15))); db.commit()
    # Authorize the GitHub user first. This lets an already installed App be
    # linked to another Fixwell account without relying on GitHub's optional
    # setup redirect after an installation update. If no installation exists,
    # github_callback sends the user to install the App with the same state.
    url = f"https://github.com/login/oauth/authorize?{urlencode({'client_id': GITHUB_APP_CLIENT_ID, 'state': state, 'redirect_uri': GITHUB_CALLBACK_URL})}"
    return {"url": url}


@app.get("/api/github/setup-callback")
async def github_setup_callback(installation_id: int | None = None, state: str | None = None,
                                setup_action: str | None = None, db: Session = Depends(get_db)):
    if state and setup_action and setup_action.casefold() in {"request", "requested"}:
        item = db.scalar(select(OAuthState).where(OAuthState.state_hash == hash_text(state), OAuthState.expires_at > now_utc()))
        if not item:
            return Response(status_code=302, headers={"Location": f"{FRONTEND_URL}/?github=expired"})
        preference = db.get(GithubSetupPreference, item.user_id) or GithubSetupPreference(user_id=item.user_id)
        preference.organization_pending = True
        preference.skipped = False
        db.add(preference); db.commit()
        return Response(status_code=302, headers={"Location": f"{FRONTEND_URL}/?github=pending"})
    if setup_action and setup_action.casefold() in {"cancel", "cancelled", "canceled"}:
        return Response(status_code=302, headers={"Location": f"{FRONTEND_URL}/?github=cancelled"})
    item = db.scalar(select(OAuthState).where(OAuthState.state_hash == hash_text(state), OAuthState.expires_at > now_utc())) if state else None
    if not item or installation_id is None:
        return Response(status_code=302, headers={"Location": f"{FRONTEND_URL}/?github=cancelled" if item else f"{FRONTEND_URL}/?github=expired"})
    item.installation_id = installation_id; db.commit()
    return Response(status_code=302, headers={"Location": f"https://github.com/login/oauth/authorize?{urlencode({'client_id': GITHUB_APP_CLIENT_ID, 'state': state, 'redirect_uri': GITHUB_CALLBACK_URL})}"})


async def app_jwt():
    import jwt
    from .config import GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY
    if not GITHUB_APP_ID or not GITHUB_APP_PRIVATE_KEY: raise HTTPException(status_code=503, detail="Configure GITHUB_APP_ID and GITHUB_APP_PRIVATE_KEY in .env.")
    if not github_private_key_configured():
        raise HTTPException(status_code=503, detail="GITHUB_APP_PRIVATE_KEY must contain the complete PEM text from the GitHub App .pem download, including its BEGIN and END lines. Do not enter the file path or client secret.")
    now = int(datetime.now(timezone.utc).timestamp())
    try:
        return jwt.encode({"iat": now-30, "exp": now+540, "iss": GITHUB_APP_ID}, GITHUB_APP_PRIVATE_KEY, algorithm="RS256")
    except Exception as error:
        raise HTTPException(status_code=503, detail="GITHUB_APP_PRIVATE_KEY could not be parsed. Replace it with the full PEM text from the GitHub App .pem download.") from error


async def installation_token(installation_id: int, github_repo_id: int | None = None) -> str:
    token = await app_jwt()
    async with httpx.AsyncClient(timeout=30) as client:
        payload = {"repository_ids": [github_repo_id]} if github_repo_id else {}
        response = await client.post(f"https://api.github.com/app/installations/{installation_id}/access_tokens", headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}, json=payload)
    response.raise_for_status(); return response.json()["token"]


async def sync_user_repositories(user: User, installation_id: int, db: Session,
                                 permitted_repository_ids: set[int] | None = None) -> list[Repository]:
    """Refresh the exact repository set granted to one user's GitHub installation."""
    token = await installation_token(installation_id)
    items = []
    async with httpx.AsyncClient(timeout=30) as client:
        page = 1
        while True:
            response = await client.get(
                "https://api.github.com/installation/repositories",
                params={"per_page": 100, "page": page},
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
            )
            response.raise_for_status()
            batch = response.json().get("repositories", [])
            items.extend(batch)
            if len(batch) < 100:
                break
            page += 1

    allowed_urls = set()
    for item in items:
        if permitted_repository_ids is not None and int(item["id"]) not in permitted_repository_ids:
            continue
        full_name = item["full_name"]
        html_url = item["html_url"].rstrip("/")
        allowed_urls.add(html_url.casefold())
        repo = db.scalar(select(Repository).where(Repository.user_id == user.id, Repository.github_repo_id == int(item["id"])))
        if not repo:
            repo = db.scalar(select(Repository).where(Repository.user_id == user.id, func.lower(Repository.github_url) == html_url.casefold()))
        if not repo:
            repo = db.scalar(select(Repository).where(Repository.user_id == user.id, func.lower(Repository.name) == full_name.casefold()))
        if not repo:
            repo = Repository(user_id=user.id, name=full_name, github_url=html_url, github_repo_id=int(item["id"]), default_branch=item.get("default_branch") or "main", local_path=None)
            db.add(repo)
        else:
            repo.name = full_name
            repo.github_url = html_url
            repo.github_repo_id = int(item["id"])
            repo.default_branch = item.get("default_branch") or repo.default_branch or "main"
            repo.local_path = None
        repo.is_available = True

    for repo in db.scalars(select(Repository).where(Repository.user_id == user.id, Repository.github_url.is_not(None))).all():
        if repo.github_url.rstrip("/").casefold() not in allowed_urls:
            repo.is_available = False
    db.commit()
    return db.scalars(select(Repository).where(Repository.user_id == user.id, Repository.is_available.is_(True)).order_by(Repository.name)).all()


@app.get("/api/github/callback")
async def github_callback(code: str | None = None, state: str | None = None, error: str | None = None,
                          db: Session = Depends(get_db)):
    github_ready()
    oauth = db.scalar(select(OAuthState).where(OAuthState.state_hash == hash_text(state), OAuthState.expires_at > now_utc())) if state else None
    if not oauth:
        return Response(status_code=302, headers={"Location": f"{FRONTEND_URL}/?github=expired"})
    if error or not code:
        db.delete(oauth); db.commit()
        return Response(status_code=302, headers={"Location": f"{FRONTEND_URL}/?github=cancelled"})
    async with httpx.AsyncClient(timeout=30) as client:
        exchange = await client.post("https://github.com/login/oauth/access_token", headers={"Accept": "application/json"}, data={"client_id": GITHUB_APP_CLIENT_ID, "client_secret": GITHUB_APP_CLIENT_SECRET, "code": code, "redirect_uri": GITHUB_CALLBACK_URL})
        exchange.raise_for_status(); access_token = exchange.json().get("access_token")
        if not access_token: raise HTTPException(status_code=400, detail="GitHub did not authorize the app.")
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/vnd.github+json"}
        who = await client.get("https://api.github.com/user", headers=headers); who.raise_for_status(); gh_user = who.json()
        installation_items = []
        page = 1
        while True:
            installations = await client.get("https://api.github.com/user/installations", params={"per_page": 100, "page": page}, headers=headers)
            installations.raise_for_status()
            batch = installations.json().get("installations", [])
            installation_items.extend(batch)
            if len(batch) < 100: break
            page += 1
    if oauth.installation_id:
        match = next((x for x in installation_items if int(x["id"]) == oauth.installation_id), None)
        belongs_to_app = bool(match) and (
            str(match.get("app_id", "")) == str(GITHUB_APP_ID)
            or str(match.get("app_slug", "")).casefold() == GITHUB_APP_SLUG.casefold()
        )
        if not match or not belongs_to_app:
            db.delete(oauth); db.commit()
            return Response(status_code=302, headers={"Location": f"{FRONTEND_URL}/?github=not-authorized"})
    else:
        match = next((x for x in installation_items if str(x.get("app_id", "")) == str(GITHUB_APP_ID) or str(x.get("app_slug", "")).casefold() == GITHUB_APP_SLUG.casefold()), None)
        if not match:
            # First-time users still need to install the App. Setup URL returns
            # with this state and then resumes the same OAuth authorization.
            install_url = f"https://github.com/apps/{GITHUB_APP_SLUG}/installations/new?{urlencode({'state': state})}"
            return Response(status_code=302, headers={"Location": install_url})
    verified_installation_id = int(match["id"])
    user_repository_ids: set[int] = set()
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            page = 1
            while True:
                accessible = await client.get(
                    f"https://api.github.com/user/installations/{verified_installation_id}/repositories",
                    params={"per_page": 100, "page": page},
                    headers={"Authorization": f"Bearer {access_token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
                )
                accessible.raise_for_status()
                batch = accessible.json().get("repositories", [])
                user_repository_ids.update(int(repo["id"]) for repo in batch if repo.get("id") is not None)
                if len(batch) < 100:
                    break
                page += 1
    except httpx.HTTPStatusError:
        db.delete(oauth); db.commit()
        return Response(status_code=302, headers={"Location": f"{FRONTEND_URL}/?github=not-authorized"})
    user = db.get(User, oauth.user_id)
    if not user: raise HTTPException(status_code=400, detail="Fixwell account no longer exists.")
    existing = db.scalar(select(GithubInstallation).where(GithubInstallation.user_id == user.id))
    if existing: existing.installation_id = verified_installation_id; existing.account_login = match["account"]["login"]; existing.account_type = match["account"]["type"]
    else: db.add(GithubInstallation(user_id=user.id, installation_id=verified_installation_id, account_login=match["account"]["login"], account_type=match["account"]["type"]))
    preference = db.get(GithubSetupPreference, user.id)
    if preference:
        preference.organization_pending = False
        preference.skipped = False
    db.query(OAuthState).filter(OAuthState.user_id == user.id).delete(); db.commit()
    try:
        connected_repositories = await sync_user_repositories(
            user, verified_installation_id, db, permitted_repository_ids=user_repository_ids,
        )
    except Exception:
        return Response(status_code=302, headers={"Location": f"{FRONTEND_URL}/?github=connected&sync=failed"})
    suffix = "empty" if not connected_repositories else "connected"
    return Response(status_code=302, headers={"Location": f"{FRONTEND_URL}/?github={suffix}&sync=ok"})


@app.post("/api/github/refresh")
async def github_refresh(user: User = Depends(require_user), db: Session = Depends(get_db)):
    installation = db.scalar(select(GithubInstallation).where(GithubInstallation.user_id == user.id))
    if not installation:
        raise HTTPException(status_code=409, detail="Connect a GitHub App installation before refreshing repositories.")
    try:
        repos = await sync_user_repositories(user, installation.installation_id, db)
    except httpx.HTTPStatusError as error:
        raise HTTPException(status_code=502, detail=f"GitHub repository refresh failed ({error.response.status_code}). Check the app installation and permissions, then try again.")
    except Exception as error:
        raise HTTPException(status_code=502, detail=f"GitHub repository refresh failed: {error}")
    return {"repositories": [repository_json(repo) for repo in repos], "count": len(repos)}


@app.post("/api/github/webhook")
async def github_webhook(request: Request, db: Session = Depends(get_db)):
    if not GITHUB_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="GitHub webhook verification is not configured.")
    body = await request.body()
    signature = request.headers.get("X-Hub-Signature-256", "")
    expected = "sha256=" + hmac.new(GITHUB_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature.")
    event_name = request.headers.get("X-GitHub-Event", "")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as error:
        raise HTTPException(status_code=400, detail="Invalid GitHub webhook payload.") from error
    installation_id = payload.get("installation", {}).get("id")
    if not installation_id:
        return {"ok": True, "ignored": True}
    installation_rows = db.scalars(select(GithubInstallation).where(
        GithubInstallation.installation_id == int(installation_id)
    )).all()
    user_ids = {row.user_id for row in installation_rows}
    if event_name == "installation" and payload.get("action") in {"deleted", "suspend"}:
        db.query(GithubInstallation).filter(GithubInstallation.installation_id == int(installation_id)).delete()
        affected_repositories = db.scalars(select(Repository).where(
            Repository.user_id.in_(user_ids), Repository.github_url.is_not(None)
        )).all() if user_ids else []
        for repo in affected_repositories:
            repo.is_available = False
    elif event_name == "installation_repositories":
        removed = payload.get("repositories_removed", [])
        removed_ids = [int(repo["id"]) for repo in removed if repo.get("id") is not None]
        if removed_ids and user_ids:
            for repo in db.scalars(select(Repository).where(
                Repository.user_id.in_(user_ids), Repository.github_repo_id.in_(removed_ids)
            )).all():
                repo.is_available = False
        # Reconcile the full list too: GitHub sends an empty removed array
        # when selection changes from all repositories to selected ones.
        for user_id in user_ids:
            user = db.get(User, user_id)
            if user:
                try:
                    await sync_user_repositories(user, int(installation_id), db)
                except Exception:
                    # Explicit removals above are still safely disabled; a
                    # later user-triggered refresh can recover from transient errors.
                    continue
    db.commit()
    return {"ok": True}


@app.get("/api/github/manage")
def github_manage(user: User = Depends(require_user), db: Session = Depends(get_db)):
    installation = db.scalar(select(GithubInstallation).where(GithubInstallation.user_id == user.id))
    if not installation:
        raise HTTPException(status_code=409, detail="Connect a GitHub App installation before managing access.")
    if installation.account_type.lower() == "organization":
        url = f"https://github.com/organizations/{installation.account_login}/settings/installations/{installation.installation_id}"
    else:
        url = f"https://github.com/settings/installations/{installation.installation_id}"
    return {"url": url}


def github_setup_guide_json(user: User, db: Session):
    installation = db.scalar(select(GithubInstallation).where(GithubInstallation.user_id == user.id))
    repositories = db.scalars(select(Repository).where(
        Repository.user_id == user.id,
        Repository.github_url.is_not(None),
        Repository.is_available.is_(True),
    ).order_by(Repository.name)).all()
    first_ticket_count = db.scalar(select(func.count(Ticket.id)).join(
        Repository, Ticket.repository_id == Repository.id,
    ).where(Ticket.user_id == user.id, Repository.user_id == user.id, Repository.github_url.is_not(None))) or 0
    preference = db.get(GithubSetupPreference, user.id)
    has_repositories = bool(repositories)
    commands_ready = has_repositories and all(
        repo.default_branch.strip() and repo.build_command.strip() and repo.test_command.strip()
        for repo in repositories
    )
    return {
        "hasInstallation": installation is not None,
        "installationAccount": installation.account_login if installation else None,
        "repositories": [repository_json(repo) for repo in repositories],
        "repositoryCount": len(repositories),
        "hasRepository": has_repositories,
        "commandsReady": bool(commands_ready),
        "firstTicketCreated": bool(first_ticket_count),
        "firstTicketCount": int(first_ticket_count),
        "skipped": bool(preference.skipped) if preference else False,
        "organizationPending": bool(preference.organization_pending) if preference else False,
        "githubAppAvailable": bool(GITHUB_APP_ID and GITHUB_APP_SLUG and GITHUB_APP_CLIENT_ID
                                   and GITHUB_APP_CLIENT_SECRET and github_private_key_configured()
                                   and GITHUB_SETUP_URL and GITHUB_CALLBACK_URL),
        "installUrl": f"https://github.com/apps/{GITHUB_APP_SLUG}/installations/new" if GITHUB_APP_SLUG else None,
        "manageUrl": installation_settings_url(installation) if installation else None,
    }


@app.get("/api/github/setup-guide")
def get_github_setup_guide(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return github_setup_guide_json(user, db)


@app.post("/api/github/setup-guide/skip")
def skip_github_setup(user: User = Depends(require_user), db: Session = Depends(get_db)):
    existing_repo = db.scalar(select(Repository.id).where(
        Repository.user_id == user.id, Repository.github_url.is_not(None), Repository.is_available.is_(True)
    ).limit(1))
    if existing_repo:
        raise HTTPException(status_code=409, detail="A GitHub repository is already connected. Continue with your first ticket.")
    preference = db.get(GithubSetupPreference, user.id)
    if not preference:
        preference = GithubSetupPreference(user_id=user.id)
        db.add(preference)
    preference.skipped = True
    db.commit()
    return github_setup_guide_json(user, db)


@app.post("/api/github/disconnect")
def github_disconnect(user: User = Depends(require_user), db: Session = Depends(get_db)):
    db.query(GithubInstallation).filter(GithubInstallation.user_id == user.id).delete()
    repos = db.scalars(select(Repository).where(Repository.user_id == user.id, Repository.github_url.is_not(None))).all()
    for repo in repos:
        repo.is_available = False
    db.commit(); return {"ok": True}


@app.get("/api/tickets")
def list_tickets(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return [ticket_json(t) for t in db.scalars(select(Ticket).where(Ticket.user_id == user.id).order_by(Ticket.created_at.desc(), Ticket.id.desc())).all()]


@app.get("/api/tickets/{code}")
def get_ticket(code: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return ticket_json(owned_ticket(db, user, code))


@app.post("/api/tickets", status_code=201)
def create_ticket(payload: TicketCreate, user: User = Depends(require_user), db: Session = Depends(get_db)):
    repo = db.scalar(select(Repository).where(Repository.id == payload.repository_id, Repository.user_id == user.id, Repository.is_available.is_(True)))
    if not repo: raise HTTPException(status_code=422, detail="Select one of your connected repositories.")
    max_id = int(db.scalar(select(func.max(Ticket.id))) or 0) + 1
    ticket = Ticket(code=f"FW-{max_id:03d}", user_id=user.id, title=payload.title.strip(), description=payload.description.strip(), repository_id=repo.id, status="Queued")
    db.add(ticket); db.flush(); db.add(QueueJob(ticket_id=ticket.id)); db.commit(); db.refresh(ticket); return ticket_json(ticket)


@app.post("/api/tickets/{code}/run", status_code=202)
def run_ticket(code: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    ticket = owned_ticket(db, user, code)
    if not ticket.repository or not ticket.repository.is_available:
        raise HTTPException(status_code=409, detail="This repository is no longer allowed by its GitHub installation. Refresh or manage access before starting a run.")
    if ticket.status in {"Running", "Needs input"}: raise HTTPException(status_code=409, detail=f"Ticket is currently {ticket.status.lower()}.")
    enqueue(db, ticket); return {"queued": True, "ticket": ticket_json(ticket)}


@app.post("/api/tickets/{code}/reply", status_code=202)
def reply_to_ticket(code: str, payload: ReplyCreate, user: User = Depends(require_user), db: Session = Depends(get_db)):
    ticket = owned_ticket(db, user, code)
    if ticket.status != "Needs input": raise HTTPException(status_code=409, detail="Ticket is not waiting for an answer.")
    latest_run = db.scalar(select(Run).where(Run.ticket_id == ticket.id).order_by(Run.id.desc()).limit(1))
    ticket.answer = payload.answer.strip(); ticket.question = None
    db.add(TicketMessage(ticket_id=ticket.id, run_id=latest_run.id if latest_run else None, role="user", content=payload.answer.strip()))
    enqueue(db, ticket)
    return {"queued": True, "ticket": ticket_json(ticket)}
