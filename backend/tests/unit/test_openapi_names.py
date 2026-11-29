"""OpenAPI schema names must be unique across routers.

Two response models with the same class name make FastAPI emit module-prefixed names
(``memreda__web__catalog__StoreOut``). The frontend's generated-type aliases refer to the plain
names, so a collision silently breaks the UI build. Found while adding the forecast preview.
"""

from __future__ import annotations

from memreda.app import create_app
from memreda.core.config import Settings


def test_no_schema_name_is_module_prefixed() -> None:
    schemas = create_app(Settings(env="dev")).openapi()["components"]["schemas"]
    prefixed = sorted(name for name in schemas if "__" in name)
    assert prefixed == [], f"rename the colliding response models: {prefixed}"


def test_the_preview_endpoint_is_documented() -> None:
    paths = create_app(Settings(env="dev")).openapi()["paths"]
    assert "post" in paths["/api/v1/forecast-previews"]
