"""The link between the MCP server and FreeCAD.

``host`` runs inside FreeCAD and executes requests on its main thread; ``client``
runs in the server process; ``launcher`` finds and starts FreeCAD; ``protocol`` is
the framing both sides share. ``host`` and ``protocol`` use only the standard library
(plus FreeCAD itself), because FreeCAD's Python must not need our dependencies.
"""
