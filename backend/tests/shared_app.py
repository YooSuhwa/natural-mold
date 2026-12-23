"""Give a test its own application without building the product's routes again.

``create_app`` takes half a second. A ``SharedApp`` takes microseconds: it serves the routes of
``app.main.app`` and has its own dependency overrides, state, middleware, exception handlers and
list of routes, so nothing that a test changes there reaches another test. A test that checks how
``create_app`` puts the application together, or changes a route itself, calls ``create_app``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from types import MappingProxyType
from typing import Any, cast

from fastapi import FastAPI
from starlette.types import Receive, Scope, Send

from app.main import app as product_app
from app.services.room_timeline_transport import install_room_timeline

type Dependency = Callable[..., Any]

_overrides: ContextVar[Mapping[Dependency, Dependency]] = ContextVar(
    "dependency_overrides", default=MappingProxyType({})
)


class _OverridesOfTheCalledApp(Mapping[Dependency, Dependency]):
    """What the shared routes read: FastAPI asks the application that a route was built with.

    A task that a request leaves running copied its context, and with it the overrides.
    """

    def __getitem__(self, dependency: Dependency) -> Dependency:
        return _overrides.get()[dependency]

    def __iter__(self) -> Iterator[Dependency]:
        return iter(_overrides.get())

    def __len__(self) -> int:
        return len(_overrides.get())


product_app.dependency_overrides = cast(dict[Dependency, Dependency], _OverridesOfTheCalledApp())


class SharedApp(FastAPI):
    def __init__(self) -> None:
        super().__init__(
            debug=product_app.debug,
            routes=product_app.routes,
            redirect_slashes=product_app.router.redirect_slashes,
            root_path=product_app.root_path,
            middleware=product_app.user_middleware,
            lifespan=product_app.router.lifespan_context,
            openapi_url=None,
        )
        self.exception_handlers.update(product_app.exception_handlers)
        for name in product_app.state:
            self.state[name] = product_app.state[name]
        assert "room_timeline" in self.state, "create_app() no longer installs the room timeline"
        install_room_timeline(self)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        token = _overrides.set(self.dependency_overrides)
        try:
            await super().__call__(scope, receive, send)
        finally:
            _overrides.reset(token)
