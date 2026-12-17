"""바깥 감시용 /health — 하나라도 실패하면 503, 응답엔 ok/fail 만(오류 내용·주소 없음), 확인마다 시간 제한."""

from __future__ import annotations

import asyncio
import json
import time

from app.shared import health
from app.shared.health import health_response


def _ok() -> None:
    return None


def _boom() -> None:
    raise RuntimeError("password=s3cret host=10.0.0.5")


def _hang() -> None:
    time.sleep(1)


def _body(resp) -> dict:
    return json.loads(resp.body)


def test_all_ok_is_200():
    resp = asyncio.run(health_response({"db": _ok, "storage": _ok, "llm": _ok}))
    assert resp.status_code == 200
    assert _body(resp) == {"status": "ok", "checks": {"db": "ok", "storage": "ok", "llm": "ok"}}


def test_one_fail_is_503_and_hides_error():
    resp = asyncio.run(health_response({"db": _ok, "storage": _boom, "llm": _ok}))
    assert resp.status_code == 503
    assert _body(resp) == {"status": "fail", "checks": {"db": "ok", "storage": "fail", "llm": "ok"}}
    assert b"s3cret" not in resp.body and b"10.0.0.5" not in resp.body


def test_hang_times_out_and_checks_run_concurrently(monkeypatch):
    monkeypatch.setattr(health, "CHECK_TIMEOUT", 0.2)

    async def timed():
        start = time.monotonic()
        resp = await health_response({"db": _hang, "storage": _hang, "llm": _ok})
        return resp, time.monotonic() - start

    resp, elapsed = asyncio.run(timed())  # 끝날 때 남은 스레드(1초)를 기다리므로 안에서 잰다
    assert elapsed < 0.9  # 차례로 돌거나 제한이 안 걸리면 넘는다
    assert _body(resp)["checks"] == {"db": "fail", "storage": "fail", "llm": "ok"}


def test_real_db_ok_and_unreachable_storage_fails(monkeypatch):
    # db 는 CI 의 실제 Postgres, storage 는 닿지 않는 주소
    monkeypatch.setattr(health.s3, "ENDPOINT", "http://127.0.0.1:1")
    monkeypatch.setattr(health.s3, "BUCKET", "health-test")
    resp = asyncio.run(health_response())
    assert resp.status_code == 503
    assert _body(resp)["checks"] == {"db": "ok", "storage": "fail"}  # llm 은 보지 않는다
