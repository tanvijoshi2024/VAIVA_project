from fastapi.testclient import TestClient
from main import app

client = TestClient(app)

def test_login_invalid():
    response = client.post("/login", json={"email": "wrong@example.com", "password": "wrong"})
    assert response.status_code == 401
