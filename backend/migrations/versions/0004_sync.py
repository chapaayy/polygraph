"""Current scope state and durable idempotency receipts."""
from alembic import op
revision="0004_sync"
down_revision="0003_data_integrity"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""CREATE TABLE scope_current (
       scope_id uuid PRIMARY KEY, source_id uuid NOT NULL,
       revision bigint NOT NULL CHECK(revision>0), snapshot_id uuid NOT NULL,
       projection_id uuid NOT NULL, source_at timestamptz NOT NULL,
       source_version text, coverage text NOT NULL CHECK(coverage IN ('complete','partial','unknown')),
       FOREIGN KEY(scope_id,source_id) REFERENCES source_scopes(id,source_id),
       FOREIGN KEY(snapshot_id,source_id,scope_id) REFERENCES source_snapshots(id,source_id,scope_id),
       FOREIGN KEY(projection_id,scope_id) REFERENCES projection_versions(id,scope_id))""")
    op.execute("""CREATE TABLE scope_product_state (
       scope_id uuid NOT NULL, source_id uuid NOT NULL, product_id uuid NOT NULL,
       last_projection_id uuid NOT NULL, presence text NOT NULL CHECK(presence IN ('present','absent')),
       first_seen timestamptz NOT NULL, last_seen timestamptz NOT NULL CHECK(last_seen>=first_seen),
       PRIMARY KEY(scope_id,product_id),
       FOREIGN KEY(scope_id,source_id) REFERENCES source_scopes(id,source_id),
       FOREIGN KEY(product_id,source_id) REFERENCES products(id,source_id),
       FOREIGN KEY(last_projection_id,scope_id) REFERENCES projection_versions(id,scope_id),
       FOREIGN KEY(last_projection_id,product_id) REFERENCES projection_presence(projection_id,product_id))""")
    op.execute("""CREATE TABLE import_receipts (
       attempt_id uuid PRIMARY KEY, scope_id uuid NOT NULL REFERENCES source_scopes(id),
       request_digest text NOT NULL CHECK(request_digest ~ '^[0-9a-f]{64}$'),
       outcome text NOT NULL CHECK(outcome IN ('applied','noop')),
       snapshot_id uuid NOT NULL REFERENCES source_snapshots(id),
       projection_id uuid NOT NULL REFERENCES projection_versions(id),
       revision bigint NOT NULL CHECK(revision>0), created_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("""CREATE TRIGGER immutable_rows BEFORE UPDATE OR DELETE ON import_receipts
       FOR EACH ROW EXECUTE FUNCTION data_immutable()""")
    for table in ("scope_current","scope_product_state","import_receipts"):
        op.execute(f"CREATE TRIGGER immutable_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION data_immutable()")

def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
