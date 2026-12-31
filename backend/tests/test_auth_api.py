import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from urllib.parse import parse_qs, urlparse
from unittest.mock import AsyncMock, patch

_db = tempfile.NamedTemporaryFile(prefix="fixwell-auth-test-", suffix=".sqlite", delete=False)
_db.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"

from fastapi.testclient import TestClient
from app.main import (FRONTEND_URL, _rate_buckets, _rate_lock,
                      app, installation_token, migrate_and_seed)
from app.db import engine, SessionLocal
from app.models import GithubInstallation, OAuthState, Repository, UserSession


def make_client():
    parsed = urlparse(FRONTEND_URL) if FRONTEND_URL else None
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed and parsed.scheme and parsed.netloc else "http://testserver"
    return TestClient(app, headers={"Origin": origin})


class AuthApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        migrate_and_seed()

    def setUp(self):
        with _rate_lock:
            _rate_buckets.clear()

    def test_auth_cookie_and_user_isolation(self):
        one = make_client()
        two = make_client()
        first = one.post("/api/auth/signup", json={"name": "Priya", "email": "one@example.test", "password": "a-long-password-1"})
        self.assertEqual(first.status_code, 201, first.text)
        self.assertIn("httponly", first.headers.get("set-cookie", "").lower())
        self.assertIn("samesite=lax", first.headers.get("set-cookie", "").lower())
        cookie = one.cookies.get("fixwell_session")
        with SessionLocal() as db:
            saved_session = db.query(UserSession).filter_by(user_id=first.json()["id"]).one()
            self.assertEqual(len(saved_session.token_hash), 64)
            self.assertNotEqual(saved_session.token_hash, cookie)
        self.assertEqual(one.get("/api/repositories").json(), [])
        with SessionLocal() as db:
            db.add(GithubInstallation(user_id=first.json()["id"], installation_id=431, account_login="priya", account_type="User"))
            db.add(Repository(user_id=first.json()["id"], name="priya/site", github_url="https://github.com/priya/site", github_repo_id=431, default_branch="main", build_command="npm run build", test_command="npm test", local_path=None, is_available=True))
            db.commit()
        managed = one.get("/api/github/manage")
        self.assertEqual(managed.status_code, 200, managed.text)
        self.assertEqual(managed.json()["url"], "https://github.com/settings/installations/431")
        with SessionLocal() as db:
            allowed = db.query(Repository).filter(Repository.user_id == first.json()["id"]).all()
        with patch("app.main.sync_user_repositories", new_callable=AsyncMock, return_value=allowed):
            refreshed = one.post("/api/github/refresh")
        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        self.assertEqual(refreshed.json()["count"], 1)
        seeded = one.get("/api/tickets").json()
        self.assertEqual(seeded, [])
        repo_id = one.get("/api/repositories").json()[0]["id"]
        created = one.post("/api/tickets", json={"title": "Account scoped ticket", "description": "A ticket owned by the first account.", "repository_id": repo_id})
        self.assertEqual(created.status_code, 201, created.text)
        code = created.json()["id"]

        second = two.post("/api/auth/signup", json={"name": "Sam", "email": "two@example.test", "password": "another-password-2"})
        self.assertEqual(second.status_code, 201, second.text)
        self.assertEqual(two.get("/api/tickets").json(), [])
        self.assertEqual(two.get("/api/repositories").json(), [])
        self.assertEqual(two.post("/api/github/refresh").status_code, 409)
        self.assertEqual(two.get(f"/api/tickets/{code}").status_code, 404)
        self.assertEqual(two.post("/api/tickets", json={"title": "Cross account", "description": "Try to use a different user's repo.", "repository_id": repo_id}).status_code, 422)

        one.post("/api/auth/logout")
        self.assertEqual(one.get("/api/auth/me").status_code, 401)
        logged_in = one.post("/api/auth/login", json={"email": "one@example.test", "password": "a-long-password-1"})
        self.assertEqual(logged_in.status_code, 200, logged_in.text)
        self.assertEqual(one.get("/api/auth/me").json()["email"], "one@example.test")
        one.patch("/api/profile", json={"name": "Priya Updated"})
        self.assertEqual(one.get("/api/auth/me").json()["name"], "Priya Updated")
        changed = one.post("/api/profile/password", json={"current_password": "a-long-password-1", "new_password": "new-long-password-3"})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(one.get("/api/auth/me").status_code, 401)
        self.assertEqual(one.post("/api/auth/login", json={"email": "one@example.test", "password": "new-long-password-3"}).status_code, 200)
        one.close(); two.close()

    def test_fresh_account_github_setup_progress(self):
        client = make_client()
        signed_up = client.post("/api/auth/signup", json={
            "name": "New User", "email": "github-guide@example.test", "password": "a-long-password-4",
        })
        self.assertEqual(signed_up.status_code, 201, signed_up.text)
        user_id = signed_up.json()["id"]

        guide = client.get("/api/github/setup-guide")
        self.assertEqual(guide.status_code, 200, guide.text)
        self.assertFalse(guide.json()["hasInstallation"])
        self.assertFalse(guide.json()["hasRepository"])
        self.assertFalse(guide.json()["firstTicketCreated"])
        self.assertFalse(guide.json()["skipped"])
        with patch.multiple(
            "app.main", GITHUB_APP_ID="1234", GITHUB_APP_SLUG="fixwell-demo",
            GITHUB_APP_CLIENT_ID="client-id", GITHUB_APP_CLIENT_SECRET="client-secret",
            GITHUB_SETUP_URL="https://example.test/api/github/setup-callback",
            GITHUB_CALLBACK_URL="https://example.test/api/github/callback",
            FRONTEND_URL="https://example.test",
        ), patch("app.main.github_private_key_configured", return_value=True):
            connect = client.get("/api/github/connect")
        self.assertEqual(connect.status_code, 200, connect.text)
        self.assertIn("https://github.com/login/oauth/authorize?", connect.json()["url"])
        self.assertEqual(client.post("/api/tickets", json={
            "title": "Blocked without a connected repo", "description": "A fresh account cannot create a ticket before connecting a repository.",
            "repository_id": 1,
        }).status_code, 422)

        skipped = client.post("/api/github/setup-guide/skip")
        self.assertEqual(skipped.status_code, 200, skipped.text)
        self.assertTrue(skipped.json()["skipped"])
        self.assertFalse(skipped.json()["hasRepository"])

        with SessionLocal() as db:
            db.add(GithubInstallation(user_id=user_id, installation_id=987654, account_login="new-user", account_type="User"))
            repository = Repository(
                user_id=user_id, name="new-user/demo-site", github_url="https://github.com/new-user/demo-site",
                github_repo_id=987654, default_branch="trunk", build_command="npm run build",
                test_command="npm test", local_path=None, is_available=True,
            )
            db.add(repository)
            db.commit()
            db.refresh(repository)
            repository_id = repository.id

        guide = client.get("/api/github/setup-guide").json()
        self.assertTrue(guide["hasInstallation"])
        self.assertTrue(guide["hasRepository"])
        self.assertTrue(guide["commandsReady"])
        self.assertTrue(guide["skipped"])
        self.assertEqual(guide["repositories"][0]["defaultBranch"], "trunk")
        created = client.post("/api/tickets", json={
            "title": "First connected ticket", "description": "This ticket uses the allowed GitHub repository.",
            "repository_id": repository_id,
        })
        self.assertEqual(created.status_code, 201, created.text)
        self.assertTrue(client.get("/api/github/setup-guide").json()["firstTicketCreated"])
        client.close()

    def test_installation_id_requires_matching_user_authorization(self):
        client = make_client()
        account = client.post("/api/auth/signup", json={
            "name": "Install Check", "email": "install-check@example.test", "password": "a-long-password-5",
        })
        self.assertEqual(account.status_code, 201, account.text)
        with patch.multiple(
            "app.main", GITHUB_APP_ID="1234", GITHUB_APP_SLUG="fixwell-demo",
            GITHUB_APP_CLIENT_ID="client-id", GITHUB_APP_CLIENT_SECRET="client-secret",
            GITHUB_SETUP_URL="https://example.test/api/github/setup-callback",
            GITHUB_CALLBACK_URL="https://example.test/api/github/callback",
            FRONTEND_URL="https://example.test",
        ), patch("app.main.github_private_key_configured", return_value=True):
            start = client.get("/api/github/connect")
            self.assertEqual(start.status_code, 200, start.text)
            state = parse_qs(urlparse(start.json()["url"]).query)["state"][0]
            setup = client.get("/api/github/setup-callback", params={"installation_id": 900, "state": state}, follow_redirects=False)
            self.assertEqual(setup.status_code, 302)

            import httpx

            class GithubResponseClient:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_args):
                    return False

                async def post(self, url, **_kwargs):
                    return httpx.Response(200, json={"access_token": "user-token"}, request=httpx.Request("POST", url))

                async def get(self, url, **_kwargs):
                    if url.endswith("/user"):
                        body = {"login": "install-check"}
                    else:
                        body = {"installations": [{"id": 901, "app_id": "1234", "app_slug": "fixwell-demo"}]}
                    return httpx.Response(200, json=body, request=httpx.Request("GET", url))

            with patch("app.main.httpx.AsyncClient", GithubResponseClient):
                callback = client.get("/api/github/callback", params={"code": "oauth-code", "state": state}, follow_redirects=False)
        self.assertEqual(callback.status_code, 302)
        self.assertIn("github=not-authorized", callback.headers["location"])
        with SessionLocal() as db:
            self.assertIsNone(db.query(GithubInstallation).filter_by(user_id=account.json()["id"]).first())
            self.assertIsNone(db.query(OAuthState).filter_by(user_id=account.json()["id"]).first())
        client.close()

    def test_callback_passes_only_user_authorized_repositories_to_sync(self):
        client = make_client()
        account = client.post("/api/auth/signup", json={
            "name": "Repo Scope", "email": "repo-scope@example.test", "password": "a-long-password-7",
        })
        self.assertEqual(account.status_code, 201, account.text)
        with patch.multiple(
            "app.main", GITHUB_APP_ID="1234", GITHUB_APP_SLUG="fixwell-demo",
            GITHUB_APP_CLIENT_ID="client-id", GITHUB_APP_CLIENT_SECRET="client-secret",
            GITHUB_SETUP_URL="https://example.test/api/github/setup-callback",
            GITHUB_CALLBACK_URL="https://example.test/api/github/callback",
            FRONTEND_URL="https://example.test",
        ), patch("app.main.github_private_key_configured", return_value=True):
            start = client.get("/api/github/connect")
            state = parse_qs(urlparse(start.json()["url"]).query)["state"][0]
            client.get("/api/github/setup-callback", params={"installation_id": 900, "state": state}, follow_redirects=False)

            import httpx

            class AuthorizedGithubClient:
                def __init__(self, *args, **kwargs):
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_args):
                    return False

                async def post(self, url, **_kwargs):
                    return httpx.Response(200, json={"access_token": "user-token"}, request=httpx.Request("POST", url))

                async def get(self, url, **_kwargs):
                    if url.endswith("/user"):
                        body = {"login": "repo-scope"}
                    elif url.endswith("/user/installations"):
                        body = {"installations": [{"id": 900, "app_id": "1234", "app_slug": "fixwell-demo", "account": {"login": "repo-scope", "type": "User"}}]}
                    else:
                        body = {"repositories": [{"id": 701, "full_name": "repo-scope/allowed-site"}]}
                    return httpx.Response(200, json=body, request=httpx.Request("GET", url))

            with patch("app.main.httpx.AsyncClient", AuthorizedGithubClient), patch(
                "app.main.sync_user_repositories", new_callable=AsyncMock, return_value=[],
            ) as sync_repositories:
                callback = client.get("/api/github/callback", params={"code": "oauth-code", "state": state}, follow_redirects=False)
        self.assertEqual(callback.status_code, 302)
        self.assertIn("github=empty", callback.headers["location"])
        self.assertEqual(sync_repositories.await_args.kwargs["permitted_repository_ids"], {701})
        with SessionLocal() as db:
            installation = db.query(GithubInstallation).filter_by(user_id=account.json()["id"]).first()
            self.assertIsNotNone(installation)
            self.assertEqual(installation.installation_id, 900)
        client.close()

    def test_signed_github_webhooks_disable_removed_access(self):
        client = make_client()
        account = client.post("/api/auth/signup", json={
            "name": "Webhook User", "email": "webhook-user@example.test", "password": "a-long-password-6",
        })
        self.assertEqual(account.status_code, 201, account.text)
        with SessionLocal() as db:
            user_id = account.json()["id"]
            db.add(GithubInstallation(user_id=user_id, installation_id=700, account_login="webhook-user", account_type="User"))
            repo = Repository(user_id=user_id, name="webhook-user/site", github_url="https://github.com/webhook-user/site", github_repo_id=701, default_branch="main", is_available=True)
            db.add(repo)
            db.commit()
            repo_id = repo.id
        payload = {"action": "removed", "installation": {"id": 700}, "repositories_removed": [{"id": 701, "full_name": "webhook-user/site"}]}
        body = json.dumps(payload).encode()
        secret = "webhook-test-secret"
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        headers = {"X-GitHub-Event": "installation_repositories", "X-Hub-Signature-256": signature}
        with patch("app.main.GITHUB_WEBHOOK_SECRET", secret):
            rejected = client.post("/api/github/webhook", content=body, headers={**headers, "X-Hub-Signature-256": "sha256=bad"})
            self.assertEqual(rejected.status_code, 401)
            accepted = client.post("/api/github/webhook", content=body, headers=headers)
            self.assertEqual(accepted.status_code, 200, accepted.text)
        with SessionLocal() as db:
            repo = db.get(Repository, repo_id)
            self.assertFalse(repo.is_available)
        client.close()

    def test_csrf_rejects_cross_origin_state_changes(self):
        client = make_client()
        rejected = client.post(
            "/api/auth/signup",
            headers={"Origin": "https://attacker.example"},
            json={"name": "Blocked", "email": "csrf-blocked@example.test", "password": "a-long-password-8"},
        )
        self.assertEqual(rejected.status_code, 403, rejected.text)
        self.assertEqual(client.post("/api/auth/signup", json={
            "name": "Allowed", "email": "csrf-allowed@example.test", "password": "a-long-password-9",
        }).status_code, 201)
        client.close()

    def test_production_cookie_flags(self):
        client = make_client()
        with patch("app.main.COOKIE_SECURE", True):
            response = client.post("/api/auth/signup", json={
                "name": "Cookie User", "email": "cookie-user@example.test", "password": "a-long-password-16",
            })
        self.assertEqual(response.status_code, 201, response.text)
        cookie = response.headers.get("set-cookie", "").lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=lax", cookie)
        self.assertIn("secure", cookie)
        client.close()

    def test_login_and_signup_are_rate_limited(self):
        client = make_client()
        with patch("app.main.AUTH_RATE_LIMIT_PER_MINUTE", 2):
            self.assertEqual(client.post("/api/auth/signup", json={
                "name": "Rate one", "email": "rate-one@example.test", "password": "a-long-password-10",
            }).status_code, 201)
            self.assertEqual(client.post("/api/auth/signup", json={
                "name": "Rate two", "email": "rate-two@example.test", "password": "a-long-password-11",
            }).status_code, 201)
            blocked_signup = client.post("/api/auth/signup", json={
                "name": "Rate three", "email": "rate-three@example.test", "password": "a-long-password-12",
            })
            self.assertEqual(blocked_signup.status_code, 429)
        with _rate_lock:
            _rate_buckets.clear()
        with patch("app.main.AUTH_RATE_LIMIT_PER_MINUTE", 2):
            self.assertEqual(client.post("/api/auth/login", json={"email": "missing@example.test", "password": "wrong"}).status_code, 401)
            self.assertEqual(client.post("/api/auth/login", json={"email": "missing@example.test", "password": "wrong"}).status_code, 401)
            blocked_login = client.post("/api/auth/login", json={"email": "missing@example.test", "password": "wrong"})
            self.assertEqual(blocked_login.status_code, 429)
        client.close()

    def test_logout_all_devices_revokes_every_session(self):
        first = make_client()
        second = make_client()
        account = first.post("/api/auth/signup", json={
            "name": "Session User", "email": "session-user@example.test", "password": "a-long-password-13",
        })
        self.assertEqual(account.status_code, 201, account.text)
        logged_in = second.post("/api/auth/login", json={
            "email": "session-user@example.test", "password": "a-long-password-13",
        })
        self.assertEqual(logged_in.status_code, 200, logged_in.text)
        result = first.post("/api/auth/logout-all")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["revokedSessions"], 2)
        self.assertEqual(first.get("/api/auth/me").status_code, 401)
        self.assertEqual(second.get("/api/auth/me").status_code, 401)
        first.close(); second.close()

    def test_password_change_revokes_other_sessions(self):
        first = make_client()
        second = make_client()
        account = first.post("/api/auth/signup", json={
            "name": "Password User", "email": "password-user@example.test", "password": "a-long-password-14",
        })
        self.assertEqual(account.status_code, 201, account.text)
        self.assertEqual(second.post("/api/auth/login", json={
            "email": "password-user@example.test", "password": "a-long-password-14",
        }).status_code, 200)
        changed = first.post("/api/profile/password", json={
            "current_password": "a-long-password-14", "new_password": "a-different-password-15",
        })
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(first.get("/api/auth/me").status_code, 401)
        self.assertEqual(second.get("/api/auth/me").status_code, 401)
        first.close(); second.close()

    def test_run_installation_token_is_scoped_to_one_repository(self):
        import httpx

        class TokenResponseClient:
            payload = None

            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, url, **kwargs):
                TokenResponseClient.payload = kwargs.get("json")
                return httpx.Response(201, json={"token": "ephemeral-token"}, request=httpx.Request("POST", url))

        with patch("app.main.app_jwt", new_callable=AsyncMock, return_value="app-jwt"), patch(
            "app.main.httpx.AsyncClient", TokenResponseClient,
        ):
            token = asyncio.run(installation_token(700, 701))
        self.assertEqual(token, "ephemeral-token")
        self.assertEqual(TokenResponseClient.payload, {"repository_ids": [701]})

    @classmethod
    def tearDownClass(cls):
        engine.dispose()
        try:
            os.unlink(_db.name)
        except OSError:
            pass


if __name__ == "__main__":
    unittest.main()
