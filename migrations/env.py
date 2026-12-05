"""Alembic's entry point: runs the migrations in `versions/` on one database.

The database is `sqlalchemy.url` when the caller sets it on the Alembic config, as the tests do, and
otherwise `DATABASE_URL`, as `alembic upgrade head` runs in Compose's migrate service. `DATABASE_URL`
is the `postgresql://` URL the other processes give psycopg; it is run through SQLAlchemy's psycopg 3
driver. Migrations are plain SQL through `op.execute`, so there is no model metadata and no autogenerate.
"""

import os

from alembic import context
from sqlalchemy import create_engine, make_url, pool

# The config's main section, empty when the CLI runs with no alembic.ini (where get_main_option would raise).
url = context.config.get_section(context.config.config_ini_section, {}).get("sqlalchemy.url")
if url is None:
    if "DATABASE_URL" not in os.environ:
        raise ValueError("sqlalchemy.url: not set on the Alembic config, and DATABASE_URL: not set")
    url = make_url(os.environ["DATABASE_URL"]).set(drivername="postgresql+psycopg")

engine = create_engine(url, poolclass=pool.NullPool)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()
