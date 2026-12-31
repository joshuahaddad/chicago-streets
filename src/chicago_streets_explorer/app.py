"""The explorer's web app: the shared endpoints, each view's own, and the built front end, from one process."""

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse

from chicago_streets_explorer import shared
from chicago_streets_explorer.flags import FlagFile
from chicago_streets_explorer.settings import Settings
from chicago_streets_explorer.store import NotExported, Store
from chicago_streets_explorer.views import compare, flags, health, live, replay, run, timespace

VIEWS = (replay, run, timespace, compare, health, live, flags)
WEB = Path(__file__).parents[2] / "explorer" / "web" / "dist"


def create_app(settings: Settings, *, web: Path = WEB) -> FastAPI:
    """The app for `settings`, serving the front end built in `web` when there is one.

    `app.state` has `settings`, `store` and `flags`. A view gets the store with `StoreDep`.
    """
    app = FastAPI(title="Explorer", docs_url="/api/docs", redoc_url=None, openapi_url="/api/openapi.json")
    app.state.settings = settings
    app.state.store = Store(data_dir=settings.data_dir)
    app.state.flags = FlagFile(settings.data_dir / "flags.jsonl")
    app.add_middleware(GZipMiddleware, minimum_size=2_000, compresslevel=1)
    app.add_exception_handler(NotExported, not_exported)
    app.include_router(shared.router)
    for view in VIEWS:
        app.include_router(view.router)

    def page(path: str) -> FileResponse:
        """The built file at `path`, or index.html, which routes every other path in the browser."""
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, f"no endpoint /{path}")
        index = web / "index.html"
        if not index.is_file():
            raise HTTPException(404, "the web app isn't built")
        file = (web / path).resolve()
        return FileResponse(file if file.is_relative_to(web.resolve()) and file.is_file() else index)

    app.add_api_route("/{path:path}", page, include_in_schema=False)
    return app


def not_exported(_request: Request, error: Exception) -> JSONResponse:
    """The 404 for something the exported files don't have."""
    return JSONResponse({"detail": str(error)}, status_code=404)
