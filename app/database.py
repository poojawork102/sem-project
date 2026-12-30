from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(
    settings.database_url,
    connect_args=connect_args,
    pool_size=50,
    max_overflow=20,
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema() -> None:
    """Small safe migration for the student-project SQLite database."""
    Base.metadata.create_all(bind=engine)
    columns = {column["name"] for column in inspect(engine).get_columns("flagged_activity_log")}
    with engine.begin() as connection:
        if "ai_anomaly_score" not in columns:
            connection.execute(text("ALTER TABLE flagged_activity_log ADD COLUMN ai_anomaly_score FLOAT"))
        if "ai_status" not in columns:
            connection.execute(text("ALTER TABLE flagged_activity_log ADD COLUMN ai_status VARCHAR(32) DEFAULT 'not_trained'"))
        if "xgb_prediction" not in columns:
            connection.execute(text("ALTER TABLE flagged_activity_log ADD COLUMN xgb_prediction VARCHAR(24)"))
        if "reasoning_chain" not in columns:
            connection.execute(text("ALTER TABLE flagged_activity_log ADD COLUMN reasoning_chain JSON"))
        if "xgb_confidence" not in columns:
            connection.execute(text("ALTER TABLE flagged_activity_log ADD COLUMN xgb_confidence FLOAT"))
    app_columns = {column["name"] for column in inspect(engine).get_columns("applications")}
    with engine.begin() as connection:
        if "reference_code" not in app_columns:
            connection.execute(text("ALTER TABLE applications ADD COLUMN reference_code VARCHAR(20)"))
        if "phone" not in app_columns:
            connection.execute(text("ALTER TABLE applications ADD COLUMN phone VARCHAR(32) DEFAULT ''"))
        if "program" not in app_columns:
            connection.execute(text("ALTER TABLE applications ADD COLUMN program VARCHAR(120) DEFAULT ''"))
        if "idempotency_key" not in app_columns:
            connection.execute(text("ALTER TABLE applications ADD COLUMN idempotency_key VARCHAR(64)"))
