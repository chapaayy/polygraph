"""Retain the user-facing name of an automatically processed narjad."""
from alembic import op
revision="0017_import_order_name"
down_revision="0016_planning_sections"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("ALTER TABLE import_jobs ADD COLUMN order_name text CHECK(length(order_name) BETWEEN 1 AND 200)")

def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
