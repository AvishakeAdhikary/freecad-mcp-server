"""The MCP server: importing ``tools`` registers everything on ``mcp``; ``main`` serves stdio."""

from __future__ import annotations

from . import tools  # noqa: F401 - registers the tools
from .runtime import CONFIG, SESSION, configure_logging, logger, mcp


def main() -> None:
    """Run the server over stdio."""
    configure_logging()
    logger.info("Starting the FreeCAD MCP server (config: %s)", CONFIG.to_dict()["config_source"])
    try:
        mcp.run()
    finally:
        SESSION.shutdown()


if __name__ == "__main__":
    main()
