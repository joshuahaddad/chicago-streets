"""The explorer's database sessions: always read-only, always with a time limit."""

from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit


def read_only_url(database_url: str, *, timeout_s: int = 120) -> str:
    """`database_url` with every session on it read-only and each statement cancelled after `timeout_s`.

    The limits are in the URL, so psycopg and ADBC both get them. They come last, so they win over the URL's own.
    """
    parts = urlsplit(database_url)
    if parts.scheme not in ("postgresql", "postgres"):
        raise ValueError("the database URL must start with postgresql://")
    query = dict(parse_qsl(parts.query))
    limits = f"-c default_transaction_read_only=on -c statement_timeout={timeout_s * 1000}"
    query["options"] = f"{query.get('options', '')} {limits}".strip()
    return urlunsplit(parts._replace(query=urlencode(query, quote_via=quote)))
