"""
统一响应外壳与 trace_id 机制测试。

对应文档：docs/README.md 第四节（通用约定）、docs/architecture.md 3.1。
"""


def test_envelope_shape(client):
    resp = client.get("/health")
    body = resp.get_json()
    assert set(body.keys()) == {"code", "message", "data", "trace_id"}
    assert body["code"] == "success"
    assert body["trace_id"], "trace_id 不应为空"


def test_trace_id_passthrough(client):
    # 请求头 X-Trace-ID 应原样透传到响应
    resp = client.get("/health", headers={"X-Trace-ID": "pytest-trace-001"})
    assert resp.get_json()["trace_id"] == "pytest-trace-001"


def test_404_uses_envelope(client):
    resp = client.get("/api/definitely-not-exists")
    assert resp.status_code == 404
    body = resp.get_json()
    assert body["code"] == "HTTP_404"
    assert body["data"] is None
    assert body["trace_id"]


def test_405_uses_envelope(client):
    # /health 只允许 GET
    resp = client.post("/health")
    assert resp.status_code == 405
    assert resp.get_json()["code"] == "HTTP_405"
