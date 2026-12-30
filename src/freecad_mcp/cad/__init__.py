"""Everything that runs inside FreeCAD.

Standard library and FreeCAD only: FreeCAD ships its own Python, which need not have
the server's dependencies. No module here imports FreeCAD at module level, so the plan
language (which shares the vocabularies and the selector matcher) and the offline tests
work on machines without it.
"""
