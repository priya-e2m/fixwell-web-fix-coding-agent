import json
import logging
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx

from app.checkpoints import UpstashCheckpointCache, checkpoint_version, load_workspace_checkpoint, save_workspace_checkpoint


class FakeSession:
    def __init__(self, run, events):
        self.run = run
        self.events = events

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def get(self, _model, _run_id):
        return self.run

    def commit(self):
        self.events.append("postgres_commit")


class CheckpointCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_enabled_cache_round_trips_with_ttl_and_postgres_first(self):
        stored = {}
        commands = []

        async def handle(request):
            command = json.loads(request.content)
            commands.append(command)
            if command[0] == "SET":
                events.append("redis_set")
                stored[command[1]] = command[2]
                return httpx.Response(200, json={"result": "OK"})
            return httpx.Response(200, json={"result": stored.get(command[1])})

        factory = lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handle), **kwargs)
        cache = UpstashCheckpointCache("https://redis.example", "test-token", ttl_seconds=90, client_factory=factory)
        events = []
        run = SimpleNamespace(workspace_snapshot="{}", workspace_snapshot_updated_at=None)
        db_factory = lambda: FakeSession(run, events)

        await save_workspace_checkpoint(7, '{"src/app.ts":"fixed"}', db_factory, cache)
        self.assertEqual(events, ["postgres_commit", "redis_set"])
        self.assertEqual(commands[0][0], "SET")
        self.assertEqual(commands[0][-2:], ["EX", "90"])
        self.assertEqual(run.workspace_snapshot, '{"src/app.ts":"fixed"}')
        cached = await cache.get("fixwell:run-checkpoint:7")
        self.assertEqual(cached["snapshot"], '{"src/app.ts":"fixed"}')
        self.assertEqual(cached["version"], checkpoint_version(run.workspace_snapshot_updated_at))

    async def test_disabled_cache_uses_postgres_without_network(self):
        calls = []

        async def handle(_request):
            calls.append(True)
            return httpx.Response(500)

        factory = lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handle), **kwargs)
        cache = UpstashCheckpointCache("", "", client_factory=factory)
        run = SimpleNamespace(workspace_snapshot='{"src/app.ts":"postgres"}', workspace_snapshot_updated_at=None)
        result = await load_workspace_checkpoint(7, lambda: FakeSession(run, []), cache)
        self.assertEqual(result, '{"src/app.ts":"postgres"}')
        self.assertEqual(calls, [])

    async def test_cache_failure_mid_run_cools_down_once_and_keeps_postgres_checkpoint(self):
        calls = []
        current_time = [10.0]
        events = []

        async def handle(request):
            calls.append(True)
            command = json.loads(request.content)
            if len(calls) == 1 and command[0] == "SET":
                events.append("redis_set")
                return httpx.Response(200, json={"result": "OK"})
            return httpx.Response(429, json={"error": "quota exceeded"})

        factory = lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(handle), **kwargs)
        cache = UpstashCheckpointCache("https://redis.example", "test-token", cooldown_seconds=30,
                                       client_factory=factory, monotonic=lambda: current_time[0])
        run = SimpleNamespace(workspace_snapshot="{}", workspace_snapshot_updated_at=None)
        db_factory = lambda: FakeSession(run, events)
        await save_workspace_checkpoint(7, '{"src/app.ts":"first checkpoint"}', db_factory, cache)
        with self.assertLogs("app.checkpoints", level=logging.WARNING) as captured:
            self.assertIsNone(await cache.get("fixwell:run-checkpoint:7"))
            await save_workspace_checkpoint(7, '{"src/app.ts":"saved in postgres"}', db_factory, cache)
            self.assertIsNone(await cache.get("fixwell:run-checkpoint:7"))
        self.assertEqual(events, ["postgres_commit", "redis_set", "postgres_commit"])
        self.assertEqual(run.workspace_snapshot, '{"src/app.ts":"saved in postgres"}')
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(captured.records), 1)
        self.assertIn("PostgreSQL remains active", captured.output[0])

    async def test_stale_redis_version_falls_back_to_postgres(self):
        timestamp = datetime(2026, 12, 30, tzinfo=timezone.utc)

        class OldCache:
            async def get(self, _key):
                return {"version": "2020-01-01T00:00:00+00:00", "snapshot": "old"}

        run = SimpleNamespace(workspace_snapshot='{"src/app.ts":"current"}', workspace_snapshot_updated_at=timestamp)
        result = await load_workspace_checkpoint(7, lambda: FakeSession(run, []), OldCache())
        self.assertEqual(result, '{"src/app.ts":"current"}')

    async def test_current_redis_version_is_used_after_postgres_validation(self):
        timestamp = datetime(2026, 12, 30, tzinfo=timezone.utc)

        class CurrentCache:
            async def get(self, _key):
                return {"version": checkpoint_version(timestamp), "snapshot": "cached checkpoint"}

        run = SimpleNamespace(workspace_snapshot="postgres checkpoint", workspace_snapshot_updated_at=timestamp)
        result = await load_workspace_checkpoint(7, lambda: FakeSession(run, []), CurrentCache())
        self.assertEqual(result, "cached checkpoint")


if __name__ == "__main__":
    unittest.main()
