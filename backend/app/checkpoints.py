"""Best-effort Upstash REST cache for PostgreSQL-backed run checkpoints."""

import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

from .config import UPSTASH_REDIS_COOLDOWN_SECONDS, UPSTASH_REDIS_REST_TOKEN, UPSTASH_REDIS_REST_URL, UPSTASH_REDIS_TTL_SECONDS
from .db import SessionLocal
from .models import Run, now_utc

logger = logging.getLogger(__name__)


class UpstashCheckpointCache:
    """Optional Redis REST cache that disables itself after a service error."""

    def __init__(self, url: str = "", token: str = "", ttl_seconds: int = 1800,
                 cooldown_seconds: int = 60, client_factory: Callable[..., Any] | None = None,
                 monotonic: Callable[[], float] = time.monotonic):
        self.url = url.strip().rstrip("/")
        self.token = token.strip()
        self.ttl_seconds = max(1, int(ttl_seconds))
        self.cooldown_seconds = max(1, int(cooldown_seconds))
        self.client_factory = client_factory or httpx.AsyncClient
        self.monotonic = monotonic
        self.disabled_until = 0.0
        self._warned = False

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.token)

    def _in_cooldown(self) -> bool:
        if self.disabled_until > self.monotonic():
            return True
        if self.disabled_until:
            self.disabled_until = 0.0
            self._warned = False
        return False

    def _disable(self, error: Exception):
        if not self._warned:
            status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
            reason = f"HTTP {status}" if status else type(error).__name__
            logger.warning("Upstash checkpoint cache paused for %s seconds after %s; PostgreSQL remains active.", self.cooldown_seconds, reason)
            self._warned = True
        self.disabled_until = self.monotonic() + self.cooldown_seconds

    async def _command(self, command: list[str]):
        if not self.enabled or self._in_cooldown():
            return None
        try:
            async with self.client_factory(timeout=httpx.Timeout(2.0, connect=1.0)) as client:
                response = await client.post(
                    self.url,
                    headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
                    json=command,
                )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict) or payload.get("error"):
                    raise RuntimeError("Upstash returned an invalid command response.")
                return payload.get("result")
        except Exception as error:
            self._disable(error)
            return None

    async def get(self, key: str) -> dict[str, Any] | None:
        result = await self._command(["GET", key])
        if not isinstance(result, str):
            return None
        try:
            value = json.loads(result)
        except (TypeError, json.JSONDecodeError):
            return None
        return value if isinstance(value, dict) else None

    async def set(self, key: str, value: dict[str, Any]) -> bool:
        result = await self._command(["SET", key, json.dumps(value, separators=(",", ":")), "EX", str(self.ttl_seconds)])
        return result == "OK"


checkpoint_cache = UpstashCheckpointCache(
    UPSTASH_REDIS_REST_URL,
    UPSTASH_REDIS_REST_TOKEN,
    UPSTASH_REDIS_TTL_SECONDS,
    UPSTASH_REDIS_COOLDOWN_SECONDS,
)


def checkpoint_version(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


async def load_workspace_checkpoint(run_id: int, session_factory=SessionLocal, cache=checkpoint_cache) -> str:
    """Try Redis first, accepting only a version matching PostgreSQL's truth."""
    cached = await cache.get(f"fixwell:run-checkpoint:{run_id}")
    with session_factory() as db:
        run = db.get(Run, run_id)
        if not run:
            return "{}"
        snapshot = run.workspace_snapshot or "{}"
        version = checkpoint_version(run.workspace_snapshot_updated_at)
    if cached and version and cached.get("version") == version and isinstance(cached.get("snapshot"), str):
        return cached["snapshot"]
    return snapshot


async def save_workspace_checkpoint(run_id: int, snapshot: str, session_factory=SessionLocal, cache=checkpoint_cache):
    """Commit PostgreSQL first, then best-effort copy that exact version to Redis."""
    saved_at = now_utc()
    with session_factory() as db:
        run = db.get(Run, run_id)
        if not run:
            raise ValueError("Cannot checkpoint a missing run.")
        run.workspace_snapshot = snapshot
        run.workspace_snapshot_updated_at = saved_at
        db.commit()
        saved_at = run.workspace_snapshot_updated_at
    try:
        await cache.set(
            f"fixwell:run-checkpoint:{run_id}",
            {"version": checkpoint_version(saved_at), "snapshot": snapshot},
        )
    except Exception as error:
        # A cache implementation or serializer problem must never undo or fail
        # a checkpoint already committed to PostgreSQL.
        if isinstance(cache, UpstashCheckpointCache):
            cache._disable(error)
        else:
            logger.warning("Checkpoint cache write failed; PostgreSQL remains active (%s).", type(error).__name__)
