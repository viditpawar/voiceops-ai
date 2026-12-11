from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from voiceops.config import Settings, get_settings
from voiceops.db.secret_password import SecretPassword
from voiceops.telemetry import instrument_engine

_engine: Engine | None = None
_session_factory: sessionmaker[Session] | None = None


def attach_password_source(engine: Engine, settings: Settings) -> None:
    """Read the password from Secrets Manager at connect time when configured."""
    if not settings.database_password_secret_arn:
        return
    password = SecretPassword.from_secrets_manager(settings.database_password_secret_arn, settings.aws_region)

    @event.listens_for(engine, "do_connect")
    def _password(_dialect, _rec, _cargs, cparams):  # type: ignore[no-untyped-def]
        cparams["password"] = password.get()

    @event.listens_for(engine, "handle_error")
    def _refresh_on_auth_failure(ctx):  # type: ignore[no-untyped-def]
        if "password authentication failed" in str(ctx.original_exception):
            password.invalidate()


def build_engine(settings: Settings) -> Engine:
    engine = create_engine(
        settings.sqlalchemy_url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_pool_size,
        pool_timeout=10,
        connect_args={"connect_timeout": 5, "options": f"-c statement_timeout={settings.db_statement_timeout_ms}"},
    )

    attach_password_source(engine, settings)

    @event.listens_for(engine, "connect")
    def _utc(dbapi_conn, _record):  # type: ignore[no-untyped-def]
        with dbapi_conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'UTC'")

    instrument_engine(engine)
    return engine


def get_engine() -> Engine:
    global _engine, _session_factory
    if _engine is None:
        _engine = build_engine(get_settings())
        _session_factory = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    get_engine()
    assert _session_factory is not None
    return _session_factory


def reset_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _session_factory = None


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional scope: commit on success, rollback on error."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()
