"""Alembic's entry point: runs the migrations in `versions/` on the database at `sqlalchemy.url`.

The caller sets `sqlalchemy.url` on the Alembic config, as a `postgresql+psycopg://` URL. Migrations
are plain SQL through `op.execute`, so there is no model metadata and no autogenerate.
"""

from alembic import context
from sqlalchemy import create_engine, pool

url = context.config.get_main_option("sqlalchemy.url")
if url is None:
    raise ValueError("sqlalchemy.url: not set on the Alembic config")

engine = create_engine(url, poolclass=pool.NullPool)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()
