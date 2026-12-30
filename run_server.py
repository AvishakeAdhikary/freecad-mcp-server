#!/usr/bin/env python
"""
Launch the FreeCAD MCP server without installing the package.

Convenient for an MCP client config that points at a source checkout:

    {
      "mcpServers": {
        "freecad": {
          "command": "python",
          "args": ["C:/freecad-mcp/run_server.py"]
        }
      }
    }

After ``uv sync`` the ``freecad-mcp`` console script does the same job.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from freecad_mcp.server import main

if __name__ == "__main__":
    main()
