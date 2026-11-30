from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool
from backend.app.config import dsn
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import URL

def migrate():
    p=conninfo_to_dict(dsn())
    url=URL.create("postgresql+psycopg",username=p["user"],password=p["password"],
                   host=p["host"],database=p["dbname"])
    engine=create_engine(url,poolclass=NullPool,connect_args={"connect_timeout":5})
    with engine.connect() as conn:
        context.configure(connection=conn,transaction_per_migration=True)
        with context.begin_transaction(): context.run_migrations()

migrate()
