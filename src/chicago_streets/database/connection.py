"""Connecting to the project's Postgres, the one way every process does it.

`DATABASE_URL_VARIABLE` names the environment variable that holds the database's URL. Each process
reads it with its own settings, so that a missing variable is reported at start-up; `connect` takes
the URL it read. A long-running process that reconnects passes `partial(connect, url)` around.
"""

import psycopg

DATABASE_URL_VARIABLE = "DATABASE_URL"


def connect(database_url: str) -> psycopg.Connection:
    """A new autocommit connection to the database at `database_url`, a libpq connection string or URL.

    Raises:
        psycopg.OperationalError: Postgres can't be reached. Its message can echo the URL.
    """
    return psycopg.connect(database_url, autocommit=True)
