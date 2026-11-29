import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from app.main import create_app


class AppTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        frontend = Path(directory)
        (frontend / "index.html").write_text("<h1>Photo Triage v2</h1>", encoding="utf-8")
        self.client = self.enterContext(TestClient(create_app(frontend, state=frontend / "state", sources=[])))

    def test_health_is_served_as_json(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_frontend_is_served_at_root(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Photo Triage v2", response.text)
