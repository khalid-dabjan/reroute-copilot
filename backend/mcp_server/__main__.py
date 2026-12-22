"""Run the MCP server over streamable HTTP: python -m mcp_server."""

from mcp.server.transport_security import TransportSecuritySettings

from app.config import get_settings
from app.logging_config import configure_logging
from mcp_server.server import build_server


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    hosts = settings.mcp_allowed_hosts
    build_server(settings).run(
        transport="streamable-http",
        host=settings.mcp_host,
        port=settings.mcp_port,
        transport_security=TransportSecuritySettings(
            allowed_hosts=hosts + [f"{h}:*" for h in hosts],
            allowed_origins=settings.mcp_allowed_origins,
        ),
    )


if __name__ == "__main__":
    main()
