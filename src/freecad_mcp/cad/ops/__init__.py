"""One module per domain: plain functions ``(session, ...) -> dict`` that drive FreeCAD.

Lengths arrive in the caller's unit with a converter and are millimetres from there on;
angles are degrees. Nothing here knows about MCP or the socket.
"""
