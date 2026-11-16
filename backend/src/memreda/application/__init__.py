"""Application layer: use cases that coordinate modules inside one unit of work.

Depends on module public APIs (``memreda.<module>.api``) and pure parts of
``memreda.core`` only. No web framework, no database library; infrastructure
is injected by the composition root (``memreda.app``).
"""
