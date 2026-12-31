"""Application entrypoint and FastAPI factory."""

import asyncio
import time
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import ROUTERS
from app.core.config import Environment, settings
from app.core.logging import get_logger, setup_logging
from app.core.tracing import configure_tracing
from app.domain.errors import AppError
from app.harness.checkpointer import (
    close_checkpointer_lifespan,
    configure_checkpointer_lifespan,
)
from app.infrastructure.db.session import get_session_factory
from app.services.platform.audit import AuditOutboxWorker
from app.services.platform.retention import RetentionWorker


async def _configure_consumed_token_store(logger: structlog.stdlib.BoundLogger) -> None:
    """Wire Redis SET NX for single-use approval tokens; TESTING stays in-memory."""
    from app.infrastructure.redis.client import redis_manager
    from app.services.approvals.consumed_store import (
        RedisConsumedTokenStore,
        configure_default_store,
    )

    if settings.environment is Environment.TESTING:
        return
    healthy = await redis_manager.health_check()
    if healthy:
        client = await redis_manager.get_client()
        configure_default_store(RedisConsumedTokenStore(client))
        logger.info("consumed_token_store.redis")
        return
    if settings.environment not in (Environment.DEVELOPMENT, Environment.TESTING):
        raise RuntimeError(
            "Redis is required for the single-use approval token store in "
            f"{settings.environment.value}. In-memory consume is not cross-worker safe."
        )
    logger.warning("consumed_token_store.in_memory_fallback")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application startup and shutdown lifespan events."""
    setup_logging()
    logger = get_logger("app.lifespan")
    configure_tracing()
    logger.info(
        "application.startup",
        app=settings.app_name,
        version=settings.app_version,
        environment=settings.environment.value,
    )
    stop_event = asyncio.Event()
    session_factory = get_session_factory()
    outbox_worker = AuditOutboxWorker(session_factory)
    retention_worker = RetentionWorker(session_factory)
    worker_tasks = [
        asyncio.create_task(outbox_worker.run(stop_event), name="audit-outbox-worker"),
        asyncio.create_task(retention_worker.run(stop_event), name="retention-worker"),
    ]
    if settings.proactive.enabled and settings.environment is not Environment.TESTING:
        from app.api.routes.query import get_query_orchestrator
        from app.services.proactive import OrchestratorSources, ProactiveWorker

        proactive_worker = ProactiveWorker.with_default_jobs(
            session_factory, OrchestratorSources(get_query_orchestrator()), settings.proactive
        )
        worker_tasks.append(
            asyncio.create_task(proactive_worker.run(stop_event), name="proactive-worker")
        )
    if settings.recording.enabled and settings.environment is not Environment.TESTING:
        from app.services.recordings import RecordingWorker

        recording_worker = RecordingWorker(session_factory)
        worker_tasks.append(
            asyncio.create_task(recording_worker.run(stop_event), name="recording-worker")
        )
    if settings.telegram.bot_token and settings.environment is not Environment.TESTING:
        from app.api.routes.query import get_query_orchestrator
        from app.integrations.telegram import TelegramClient
        from app.services.speech import get_shared_transcriber
        from app.services.telegram.bot import TelegramBot

        bot = TelegramBot(
            TelegramClient(settings.telegram),
            get_query_orchestrator(),
            session_factory,
            transcriber=get_shared_transcriber(),
        )
        worker_tasks.append(asyncio.create_task(bot.run(stop_event), name="telegram-bot"))
    if settings.auth_enforced and not settings.security.api_key:
        logger.error(
            "security.api_key_missing",
            detail=(
                "No SECURITY__API_KEY is configured while authentication is enforced; "
                "authenticated endpoints will reject all requests."
            ),
        )
    await _configure_consumed_token_store(logger)
    checkpointer_cm = await configure_checkpointer_lifespan(logger)

    warmup_task: asyncio.Task[None] | None = None
    if settings.environment is not Environment.TESTING:
        from app.core.warmup import begin_warmup, mark_warm

        begin_warmup()

        async def _warmup() -> None:
            """Load what the first knowledge question would otherwise wait for.

            The embedding model, the chat route's knowledge pipeline, and one dense search
            (a requester that owns nothing, so it reads the index without returning text).
            """
            try:
                from app.api.routes.query import get_query_orchestrator
                from app.domain.models.retrieval import RetrievalQuery
                from app.services.retrieval.factory import get_shared_embedding_service

                logger.info("embedding.model_warmup_start")
                embedding_svc = get_shared_embedding_service()
                await embedding_svc.embed_query("khởi động mô hình kiểm tra")
                logger.info("embedding.model_warmup_complete")
                pipeline = get_query_orchestrator()._live_pipeline()
                await pipeline.run_with_sufficiency(
                    RetrievalQuery(
                        original_query="khởi động",
                        search_query="khởi động",
                        requester_id="warmup",
                        llm_rewrite=False,
                    )
                )
                logger.info("knowledge.pipeline_warmup_complete")
            except Exception as exc:  # noqa: BLE001 - warmup error should not block boot
                logger.warning("knowledge.warmup_failed", error=str(exc))
            finally:
                mark_warm()

        # Keep a reference: an unreferenced task can be garbage-collected mid-run.
        warmup_task = asyncio.create_task(_warmup(), name="knowledge-warmup")

    try:
        yield
    finally:
        stop_event.set()
        if warmup_task is not None and not warmup_task.done():
            warmup_task.cancel()
        await asyncio.gather(*worker_tasks, return_exceptions=True)
        await close_checkpointer_lifespan(checkpointer_cm, logger)
        try:
            from app.harness.runtime import get_default_context_runtime

            await get_default_context_runtime().consolidation_worker.drain()
        except Exception as exc:  # noqa: BLE001 - shutdown drain must not block exit
            logger.debug("consolidation_worker_drain_failed", error=str(exc))
        logger.info("application.shutdown")


def create_app() -> FastAPI:
    """Build the FastAPI app: CORS, request-context logging, error handlers and routers.

    Each router is mounted once at the root path; only the OpenAPI docs use
    `settings.api_prefix`.
    """
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        debug=settings.debug,
        lifespan=lifespan,
        docs_url=f"{settings.api_prefix}/docs" if settings.docs_enabled else None,
        redoc_url=f"{settings.api_prefix}/redoc" if settings.docs_enabled else None,
        openapi_url=f"{settings.api_prefix}/openapi.json" if settings.docs_enabled else None,
    )

    # Credentials stay disabled: authentication is header-based, never cookie-based.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.security.cors_allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-API-Key",
            "X-User-ID",
            "X-Request-ID",
        ],
    )

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next) -> Response:
        """Bind a request id to the log context and report latency on the response."""
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            path=request.url.path,
            method=request.method,
        )

        start_time = time.perf_counter()
        logger = get_logger("app.http")
        logger.info("http.request.received")

        try:
            response: Response = await call_next(request)
            latency_ms = (time.perf_counter() - start_time) * 1000
            response.headers["X-Request-ID"] = request_id
            response.headers["X-Response-Time-Ms"] = f"{latency_ms:.2f}"
            logger.info(
                "http.request.completed",
                status_code=response.status_code,
                latency_ms=round(latency_ms, 2),
            )
            return response
        except Exception as exc:  # noqa: BLE001 - log then re-raise unhandled request errors
            latency_ms = (time.perf_counter() - start_time) * 1000
            logger.error(
                "http.request.failed",
                error=str(exc),
                latency_ms=round(latency_ms, 2),
                exc_info=True,
            )
            raise

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        """Turn a domain error into its JSON envelope and status code."""
        logger = get_logger("app.error")
        logger.warning(
            "domain.error",
            error_code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
            details=exc.details,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.to_dict(),
        )

    @app.exception_handler(Exception)
    async def generic_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Log an unhandled error and answer a generic 500 without internals."""
        logger = get_logger("app.error")
        logger.error("unhandled.error", error=str(exc), exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": {
                    "code": "INTERNAL_SERVER_ERROR",
                    "message": "Đã xảy ra lỗi máy chủ không mong muốn.",
                    "details": {},
                }
            },
        )

    for router in ROUTERS:
        app.include_router(router)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
    )
