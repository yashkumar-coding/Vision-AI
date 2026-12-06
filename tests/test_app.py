import io
import re
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from database import Base, User
from services.gemini_service import GeminiServiceError


class FakeGeminiService:
    configured = True

    def __init__(self):
        self.calls = []
        self.failure = None

    def generate(self, messages, private_upload_dir, legacy_upload_dir):
        self.calls.append((messages, private_upload_dir, legacy_upload_dir))
        if self.failure:
            raise self.failure
        return "## Image notes\n\n- A useful response."


class VisionApiTests(unittest.TestCase):
    def setUp(self):
        with main._login_failures_lock:
            main._login_failures.clear()
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine, autoflush=False, autocommit=False)

        def override_db():
            db = self.session_factory()
            try:
                yield db
            finally:
                db.close()

        self.override_db = override_db
        main.app.dependency_overrides[main.get_db] = self.override_db
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_upload_dir = main.PRIVATE_UPLOAD_DIR
        main.PRIVATE_UPLOAD_DIR = Path(self.temp_dir.name)
        self.fake_gemini = FakeGeminiService()
        self.original_gemini_service = main.gemini_service
        main.gemini_service = self.fake_gemini
        self.client = TestClient(main.app)
        self.assertEqual(self.client.get("/", follow_redirects=False).headers["location"], "/register")
        self.test_username = "my_choice-42"
        response = self.client.post(
            "/register",
            data={
                "username": self.test_username,
                "password": "safe-test-password",
                "confirm_password": "safe-test-password",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 303)

    def tearDown(self):
        self.client.close()
        main.app.dependency_overrides.clear()
        main.PRIVATE_UPLOAD_DIR = self.original_upload_dir
        main.gemini_service = self.original_gemini_service
        self.temp_dir.cleanup()
        self.engine.dispose()

    def create_png(self):
        image_buffer = io.BytesIO()
        Image.new("RGB", (4, 4), color="cyan").save(image_buffer, format="PNG")
        image_buffer.seek(0)
        return image_buffer.getvalue()

    def test_registration_uses_user_chosen_unique_username_and_stores_only_a_password_hash(self):
        anonymous = TestClient(main.app)
        try:
            form_response = anonymous.get("/register")
            form = form_response.text
            username_value = re.search(r'<input[^>]*id="username"[^>]*value="([^"]*)"', form)
            self.assertEqual(form_response.status_code, 200)
            self.assertIsNotNone(username_value)
            self.assertEqual(username_value.group(1), "")
            registration_inputs = re.findall(r'<input[^>]*name="([^"]+)"', form)
            self.assertEqual(
                registration_inputs,
                ["username", "password", "confirm_password"],
            )
            self.assertNotRegex(form, r'<input[^>]*id="username"[^>]*readonly')

            mismatch = anonymous.post(
                "/register",
                data={
                    "username": "chosen_name",
                    "password": "safe-test-password",
                    "confirm_password": "not-the-same",
                },
                follow_redirects=False,
            )
            self.assertEqual(mismatch.status_code, 400)
            self.assertIn("Passwords do not match", mismatch.text)

            invalid_username = anonymous.post(
                "/register",
                data={
                    "username": "Bad Name",
                    "password": "safe-test-password",
                    "confirm_password": "safe-test-password",
                },
                follow_redirects=False,
            )
            self.assertEqual(invalid_username.status_code, 400)

            duplicate_username = anonymous.post(
                "/register",
                data={
                    "username": self.test_username.upper(),
                    "password": "safe-test-password",
                    "confirm_password": "safe-test-password",
                },
                follow_redirects=False,
            )
            self.assertEqual(duplicate_username.status_code, 400)
        finally:
            anonymous.close()

        db = self.session_factory()
        try:
            user = db.query(User).filter_by(username=self.test_username).one()
            self.assertNotEqual(user.password_hash, "safe-test-password")
            self.assertTrue(main.verify_password("safe-test-password", user.password_hash))
            columns = {column["name"] for column in inspect(self.engine).get_columns("users")}
            self.assertEqual(columns, {"id", "username", "password_hash", "created_at"})
        finally:
            db.close()

    def test_login_uses_username_and_sets_secure_session_cookie(self):
        self.client.post("/logout", follow_redirects=False)
        login_page = self.client.get("/login")
        input_names = re.findall(r'<input[^>]*name="([^"]+)"', login_page.text)
        self.assertEqual(input_names, ["username", "password"])
        self.assertNotIn("Google", login_page.text)
        self.assertNotIn("email", login_page.text.lower())

        username_login = self.client.post(
            "/login",
            data={"username": self.test_username.lower(), "password": "safe-test-password"},
            follow_redirects=False,
        )
        self.assertEqual(username_login.status_code, 303)
        cookie = username_login.headers["set-cookie"].lower()
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=lax", cookie)
        self.assertIn(f"max-age={main.SESSION_MAX_AGE}", cookie)
        self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 200)

        logout = self.client.post("/logout", follow_redirects=False)
        self.assertEqual(logout.status_code, 303)
        self.assertEqual(self.client.get("/", follow_redirects=False).status_code, 303)
        incorrect_password = self.client.post(
            "/login",
            data={"username": self.test_username, "password": "incorrect-password"},
            follow_redirects=False,
        )
        self.assertEqual(incorrect_password.status_code, 400)
        self.assertIn("Invalid username or password", incorrect_password.text)

        secure_client = TestClient(main.app, base_url="https://secure.test")
        try:
            secure_login = secure_client.post(
                "/login",
                data={
                    "username": self.test_username,
                    "password": "safe-test-password",
                },
                follow_redirects=False,
            )
            self.assertEqual(secure_login.status_code, 303)
            self.assertIn("secure", secure_login.headers["set-cookie"].lower())
        finally:
            secure_client.close()

    def test_login_rate_limit_and_unauthenticated_route_protection(self):
        anonymous = TestClient(main.app)
        try:
            self.assertNotIn("/auth/google", [route.path for route in main.app.routes])
            root = anonymous.get("/", follow_redirects=False)
            self.assertEqual(root.status_code, 303)
            self.assertEqual(root.headers["location"], "/login")
            self.assertEqual(anonymous.get("/api/conversations").status_code, 401)
            self.assertEqual(anonymous.get("/api/settings").status_code, 401)

            for _ in range(main.LOGIN_RATE_LIMIT):
                response = anonymous.post(
                    "/login",
                    data={"username": "not-a-user", "password": "wrong-password"},
                    follow_redirects=False,
                )
                self.assertEqual(response.status_code, 400)
            limited = anonymous.post(
                "/login",
                data={"username": "not-a-user", "password": "wrong-password"},
                follow_redirects=False,
            )
            self.assertEqual(limited.status_code, 429)
            self.assertGreater(int(limited.headers["Retry-After"]), 0)
        finally:
            anonymous.close()

    def test_real_routes_persist_chat_and_private_image(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/api/settings").status_code, 200)
        settings_text = self.client.get("/api/settings").text
        self.assertNotIn("VISION_API_KEY", settings_text)

        created = self.client.post("/api/conversations")
        self.assertEqual(created.status_code, 201)
        conversation_id = created.json()["id"]

        sent = self.client.post(
            f"/api/conversations/{conversation_id}/messages",
            data={"message": "What is in this picture?"},
            files={"image": ("sample.png", self.create_png(), "image/png")},
        )
        self.assertEqual(sent.status_code, 200, sent.text)
        result = sent.json()
        self.assertEqual(result["conversation"]["title"], "What is in this picture?")
        self.assertIn("<h2>Image notes</h2>", result["assistant_message"]["html"])
        self.assertIn("<li>A useful response.</li>", result["assistant_message"]["html"])
        image_response = self.client.get(result["user_message"]["image_url"])
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(image_response.headers["content-type"], "image/png")

        conversation = self.client.get(f"/api/conversations/{conversation_id}").json()
        self.assertEqual([message["role"] for message in conversation["messages"]], ["user", "model"])
        self.assertEqual(len(self.fake_gemini.calls), 1)
        self.assertEqual(self.fake_gemini.calls[0][0][-1].message, "What is in this picture?")

        renamed = self.client.patch(
            f"/api/conversations/{conversation_id}",
            json={"title": "Visual review"},
        )
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["title"], "Visual review")

        regenerated = self.client.post(f"/api/conversations/{conversation_id}/regenerate")
        self.assertEqual(regenerated.status_code, 200)
        self.assertEqual(len(self.fake_gemini.calls), 2)

        removed = self.client.delete(f"/api/conversations/{conversation_id}")
        self.assertEqual(removed.status_code, 204)
        self.assertEqual(self.client.get("/api/conversations").json(), [])

    def test_invalid_images_and_empty_messages_are_rejected(self):
        conversation_id = self.client.post("/api/conversations").json()["id"]
        empty = self.client.post(
            f"/api/conversations/{conversation_id}/messages",
            data={"message": "   "},
        )
        self.assertEqual(empty.status_code, 400)

        invalid = self.client.post(
            f"/api/conversations/{conversation_id}/messages",
            data={"message": "Please inspect"},
            files={"image": ("not-image.png", b"not an image", "image/png")},
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(len(self.fake_gemini.calls), 0)

    def test_quota_failure_is_safe_and_keeps_the_user_message(self):
        self.fake_gemini.failure = GeminiServiceError("Quota is unavailable.", status_code=429)
        conversation_id = self.client.post("/api/conversations").json()["id"]
        response = self.client.post(
            f"/api/conversations/{conversation_id}/messages",
            data={"message": "Try this prompt"},
        )
        self.assertEqual(response.status_code, 429)
        self.assertTrue(response.json()["message_saved"])
        self.assertNotIn("API key", response.text)

        conversation = self.client.get(f"/api/conversations/{conversation_id}").json()
        self.assertEqual(len(conversation["messages"]), 1)

    def test_conversations_are_private_to_their_owner(self):
        conversation_id = self.client.post("/api/conversations").json()["id"]
        other_client = TestClient(main.app)
        try:
            registration = other_client.post(
                "/register",
                data={
                    "username": "another_user",
                    "password": "another-safe-password",
                    "confirm_password": "another-safe-password",
                },
                follow_redirects=False,
            )
            self.assertEqual(registration.status_code, 303)
            response = other_client.get(f"/api/conversations/{conversation_id}")
            self.assertEqual(response.status_code, 404)
        finally:
            other_client.close()


if __name__ == "__main__":
    unittest.main()
