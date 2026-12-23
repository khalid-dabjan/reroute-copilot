from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.agent.runtime import AgentRuntime
from app.agent.tools import AirlineReads
from app.api.health import router as health_router
from app.api.runs import router as runs_router
from app.config import Settings, get_settings
from app.db.session import create_engine, create_sessionmaker
from app.llm.transport import AnthropicTransport, LLMTransport
from app.logging_config import configure_logging


def create_app(
    settings: Settings | None = None,
    *,
    transport: LLMTransport | None = None,
    reads: AirlineReads | None = None,
) -> FastAPI:
    """Tests pass a fake transport and an in-memory MCP server."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        app.state.sessionmaker = create_sessionmaker(engine)
        key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else ""
        anthropic = (
            AnthropicTransport(
                key,
                timeout_seconds=settings.llm_timeout_seconds,
                max_retries=settings.llm_max_retries,
            )
            if key and transport is None
            else None
        )
        app.state.agent = AgentRuntime(
            settings,
            engine,
            app.state.sessionmaker,
            transport or anthropic,
            reads or AirlineReads(settings.mcp_url),
        )
        await app.state.agent.open()
        yield
        await app.state.agent.close()
        if anthropic is not None:
            await anthropic.close()
        await engine.dispose()

    app = FastAPI(title="Reroute Copilot", lifespan=lifespan)
    app.include_router(health_router, prefix="/api")
    app.include_router(runs_router, prefix="/api")
    return app


app = create_app()
