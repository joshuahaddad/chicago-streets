"""`python -m explorer.server`: run the explorer on EXPLORER_HOST and EXPLORER_PORT."""

import uvicorn

from explorer.server.app import create_app
from explorer.server.settings import Settings

if __name__ == "__main__":
    settings = Settings.from_environment()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)
