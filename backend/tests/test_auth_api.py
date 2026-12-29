import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

_db = tempfile.NamedTemporaryFile(prefix="fixwell-auth-test-", suffix=".sqlite", delete=False)
_db.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_db.name}"

from fastapi.testclient import TestClient
from app.main import app, migrate_and_seed
from app.db import engine, SessionLocal
from app.models import GithubInstallation, Repository


class AuthApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        migrate_and_seed()

    def test_auth_cookie_and_user_isolation(self):
        one = TestClient(app)
        two = TestClient(app)
        first = one.post("/api/auth/signup", json={"name": "Priya", "email": "one@example.test", "password": "a-long-password-1"})
        self.assertEqual(first.status_code, 201, first.text)
        self.assertIn("httponly", first.headers.get("set-cookie", "").lower())
        self.assertEqual(len(one.get("/api/repositories").json()), 2)
        with SessionLocal() as db:
            db.add(GithubInstallation(user_id=first.json()["id"], installation_id=431, account_login="priya", account_type="User"))
            db.commit()
        managed = one.get("/api/github/manage")
        self.assertEqual(managed.status_code, 200, managed.text)
        self.assertEqual(managed.json()["url"], "https://github.com/settings/installations/431")
        with SessionLocal() as db:
            allowed = db.query(Repository).filter(Repository.user_id == first.json()["id"]).all()
        with patch("app.main.sync_user_repositories", new_callable=AsyncMock, return_value=allowed):
            refreshed = one.post("/api/github/refresh")
        self.assertEqual(refreshed.status_code, 200, refreshed.text)
        self.assertEqual(refreshed.json()["count"], 2)
        seeded = one.get("/api/tickets").json()
        self.assertEqual(len(seeded), 10)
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
        client = TestClient(app)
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
        self.assertIn("https://github.com/apps/fixwell-demo/installations/new?state=", connect.json()["url"])
        self.assertEqual(client.post("/api/tickets", json={
            "title": "Blocked without a connected repo", "description": "A fresh account cannot use a local demo repo.",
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
        self.assertFalse(guide["skipped"])
        self.assertEqual(guide["repositories"][0]["defaultBranch"], "trunk")
        created = client.post("/api/tickets", json={
            "title": "First connected ticket", "description": "This ticket uses the allowed GitHub repository.",
            "repository_id": repository_id,
        })
        self.assertEqual(created.status_code, 201, created.text)
        self.assertTrue(client.get("/api/github/setup-guide").json()["firstTicketCreated"])
        client.close()

    @classmethod
    def tearDownClass(cls):
        engine.dispose()
        try:
            os.unlink(_db.name)
        except OSError:
            pass


if __name__ == "__main__":
    unittest.main()
