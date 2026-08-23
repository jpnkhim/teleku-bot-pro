import pytest
import urllib.request
import json
import os
import time
from main import start_health_check_server

def test_health_check_endpoint():
    os.environ["PORT"] = "8999"
    start_health_check_server()
    time.sleep(0.3)

    req = urllib.request.Request("http://127.0.0.1:8999/health")
    with urllib.request.urlopen(req, timeout=3) as resp:
        assert resp.status == 200
        assert "application/json" in resp.headers.get("Content-Type", "")
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "healthy"
        assert data["service"] == "teleku-bot"
        assert data["environment"] == "koyeb-free"

    root_req = urllib.request.Request("http://127.0.0.1:8999/")
    with urllib.request.urlopen(root_req, timeout=3) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "healthy"
