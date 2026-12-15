"""바깥 감시(Zabbix)용 `/health` — 의존성마다 짧게 확인하고 하나라도 실패하면 503.

공개 주소라 응답에는 항목 이름과 ok/fail 만 넣는다. 오류 내용·주소는 서버 로그에만 남긴다.
확인은 동시에 돌고 각각 2초 제한이라 전체도 2초 남짓이다.

- db: SELECT 1
- storage: 이력서·영상 버킷 head_bucket (온프레미스는 SeaweedFS)
- llm: 에이전트 채팅 백엔드(`AGENT_CHAT_BACKEND`, 기본 anthropic)에 닿는가 — 생성 없이 모델 목록·버전만 본다.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable

import anthropic
import boto3
import httpx
from botocore.config import Config
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.agent.backends import DEFAULT_BACKEND
from app.agent.backends.ollama_backend import DEFAULT_HOST as OLLAMA_DEFAULT_HOST
from app.db import engine
from app.shared import s3

logger = logging.getLogger(__name__)

CHECK_TIMEOUT = 2.0


def _db() -> None:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))


def _storage() -> None:
    # s3._client() 는 시간 제한이 없어(기본 60초 + 재시도) 따로 만든다 — 저장소가 멈추면 스레드가 쌓인다
    boto3.client(
        "s3",
        region_name=s3.REGION,
        endpoint_url=s3.ENDPOINT or f"https://s3.{s3.REGION}.amazonaws.com",
        config=Config(
            connect_timeout=CHECK_TIMEOUT,
            read_timeout=CHECK_TIMEOUT,
            retries={"max_attempts": 1},
            s3={"addressing_style": "path" if s3.ENDPOINT else "virtual"},
        ),
    ).head_bucket(Bucket=s3.BUCKET)


def _llm() -> None:
    backend = os.getenv("AGENT_CHAT_BACKEND", "").strip().lower() or DEFAULT_BACKEND
    if backend == "ollama":
        host = (os.getenv("OLLAMA_HOST") or OLLAMA_DEFAULT_HOST).rstrip("/")
        httpx.get(f"{host}/api/version", timeout=CHECK_TIMEOUT).raise_for_status()
    else:  # 모델 목록은 과금되지 않는다
        anthropic.Anthropic(timeout=CHECK_TIMEOUT, max_retries=0).models.list(limit=1)


CHECKS: dict[str, Callable[[], None]] = {"db": _db, "storage": _storage, "llm": _llm}


async def _run(name: str, check: Callable[[], None]) -> str:
    try:
        await asyncio.wait_for(asyncio.to_thread(check), timeout=CHECK_TIMEOUT)
    except Exception as e:  # 어떤 실패든 fail — 이유는 로그에만
        logger.warning("health_check_failed", extra={"check": name, "error": f"{type(e).__name__}: {e}"})
        return "fail"
    return "ok"


async def health_response(checks: dict[str, Callable[[], None]] | None = None) -> JSONResponse:
    checks = CHECKS if checks is None else checks
    results = await asyncio.gather(*(_run(name, c) for name, c in checks.items()))
    statuses = dict(zip(checks, results, strict=True))
    ok = all(s == "ok" for s in statuses.values())
    return JSONResponse(
        {"status": "ok" if ok else "fail", "checks": statuses},
        status_code=200 if ok else 503,
        headers={"Cache-Control": "no-store"},
    )
