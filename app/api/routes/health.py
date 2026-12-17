"""Health and readiness probe endpoints with real dependency checks."""

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.infrastructure.db.session import get_session_factory
from app.infrastructure.redis.client import redis_manager

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Health"])

PROBE_TIMEOUT_SECONDS = 2.0


class HealthResponse(BaseModel):
    """Liveness answer: the process is up, with its name, version and environment."""

    status: str = "ok"
    app: str
    version: str
    environment: str


class ReadinessResponse(BaseModel):
    """Readiness answer with the verdict of each dependency probe."""

    status: str
    checks: dict[str, Any]


async def check_database() -> bool:
    """Verify the application database answers a trivial query."""
    try:
        session_factory = get_session_factory()

        async def _probe() -> None:
            async with session_factory() as session:
                await session.execute(text("SELECT 1"))

        await asyncio.wait_for(_probe(), timeout=PROBE_TIMEOUT_SECONDS)
        return True
    except (TimeoutError, OSError, RuntimeError, SQLAlchemyError):
        return False
    except Exception:  # noqa: BLE001 - a probe reports a verdict, it never raises
        logger.warning("health_database_probe_failed", exc_info=True)
        return False


async def check_redis() -> bool:
    """Verify Redis responds to PING."""
    try:
        return await asyncio.wait_for(redis_manager.health_check(), timeout=PROBE_TIMEOUT_SECONDS)
    except (TimeoutError, OSError, RuntimeError):
        return False
    except Exception:  # noqa: BLE001 - a probe reports a verdict, it never raises
        logger.warning("health_redis_probe_failed", exc_info=True)
        return False


def check_configuration() -> bool:
    """Report whether mandatory runtime configuration is present and valid."""
    try:
        if not settings.database.url or not settings.database.url.strip():
            return False
        if settings.embedding.dimensions <= 0 or not settings.embedding.model:
            return False
        if settings.auth_enforced and not (
            settings.security.api_key and settings.security.api_key.strip()
        ):
            return False

        # Validate Google credentials only when explicitly configured
        secrets_file = settings.google.client_secrets_file
        if secrets_file:
            from app.core.config import PROJECT_ROOT

            path = Path(secrets_file)
            if not path.is_absolute():
                path = PROJECT_ROOT / path
            if path.is_file():
                try:
                    content = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(content, dict) or not (
                        "web" in content or "installed" in content
                    ):
                        return False
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    return False

        return True
    except (OSError, ValueError, TypeError, RuntimeError, AttributeError):
        return False


@router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Liveness Probe",
)
async def health_check() -> HealthResponse:
    """Return application liveness status."""
    return HealthResponse(
        status="ok",
        app=settings.app_name,
        version=settings.app_version,
        environment=settings.environment.value,
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    summary="Readiness Probe",
)
async def readiness_check() -> ReadinessResponse | JSONResponse:
    """Return readiness from live database and Redis checks and whether the models are loaded."""
    from app.core.config import Environment
    from app.core.warmup import is_warm

    db_ok, redis_ok = await asyncio.gather(check_database(), check_redis())
    config_ok = check_configuration()
    models_ok = is_warm()
    is_ready = db_ok and redis_ok and config_ok and models_ok

    checks = {
        "database": {"status": "ok" if db_ok else "error"},
        "redis": {"status": "ok" if redis_ok else "error"},
        "configuration": {"status": "ok" if config_ok else "error"},
        "models": {"status": "ok" if models_ok else "loading"},
    }
    if is_ready:
        return ReadinessResponse(status="ready", checks=checks)

    # In production without debug, conceal granular internal dependency details
    if settings.environment == Environment.PRODUCTION and not settings.debug:
        return JSONResponse(status_code=503, content={"status": "degraded"})
    return JSONResponse(status_code=503, content={"status": "degraded", "checks": checks})


__all__ = [
    "check_configuration",
    "check_database",
    "check_redis",
    "router",
]
