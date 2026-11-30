"""Initial storage registry."""
from pathlib import Path
from alembic import op
revision="0001_storage"
down_revision=None
branch_labels=None
depends_on=None

def upgrade():
    # The catalog migration is fixed to this initial version.
    sql=(Path(__file__).resolve().parents[2]/"app/storage/schema.sql").read_text()
    for statement in sql.split(";"):
        if statement.strip(): op.execute(statement)

def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
