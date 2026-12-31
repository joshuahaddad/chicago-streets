"""`python -m chicago_streets_explorer`: run the explorer on EXPLORER_HOST and EXPLORER_PORT."""

import uvicorn

from chicago_streets_explorer.app import create_app
from chicago_streets_explorer.settings import Settings

if __name__ == "__main__":
    settings = Settings.from_environment()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)
