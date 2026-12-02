"""Durable user-facing import history, independent of temporary upload jobs."""
from alembic import op
revision="0018_narjad_history"
down_revision="0017_import_order_name"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""CREATE TABLE narjad_history (
        id uuid PRIMARY KEY, source_id uuid NOT NULL, scope_id uuid NOT NULL,
        actor text NOT NULL CHECK(length(actor) BETWEEN 1 AND 200),
        filename text NOT NULL CHECK(length(filename) BETWEEN 1 AND 255),
        order_name text NOT NULL CHECK(length(order_name) BETWEEN 1 AND 200),
        source_at timestamptz NOT NULL, created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL DEFAULT now(),
        state text NOT NULL CHECK(state IN ('pending','applied','noop','failed','cancelled','expired')),
        error_code text CHECK(length(error_code)<=100),
        summary jsonb CHECK(jsonb_typeof(summary)='object' AND octet_length(summary::text)<=8192),
        FOREIGN KEY(scope_id,source_id) REFERENCES source_scopes(id,source_id))""")
    op.execute("CREATE INDEX narjad_history_order ON narjad_history(created_at DESC,id DESC)")

def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
