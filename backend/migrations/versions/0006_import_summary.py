"""Bounded aggregate import history, no raw preview payload."""
from alembic import op
revision="0006_import_summary"
down_revision="0005_import_jobs"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""ALTER TABLE import_jobs ADD COLUMN summary jsonb
        CHECK(summary IS NULL OR (jsonb_typeof(summary)='object' AND octet_length(summary::text)<=4096))""")
    op.execute("CREATE INDEX import_jobs_created ON import_jobs(created_at DESC,id DESC)")

def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
