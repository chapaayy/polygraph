"""Bounded import job metadata; confirmation payload is temporary."""
from alembic import op
revision="0005_import_jobs"
down_revision="0004_sync"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""CREATE TABLE import_jobs (
        id uuid PRIMARY KEY, source_id uuid NOT NULL, scope_id uuid NOT NULL,
        actor text NOT NULL CHECK(length(actor) BETWEEN 1 AND 200),
        filename text NOT NULL CHECK(length(filename) BETWEEN 1 AND 255),
        source_at timestamptz NOT NULL, source_version text CHECK(length(source_version)<=200),
        coverage text NOT NULL CHECK(coverage IN ('complete','partial','unknown')),
        state text NOT NULL CHECK(state IN ('uploading','queued','preview','confirmed','applying','applied','noop','failed','cancelled','expired')),
        object_id uuid, file_digest text CHECK(file_digest ~ '^[0-9a-f]{64}$'),
        attempts integer NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),
        error_code text CHECK(length(error_code)<=100),
        cleanup_pending boolean NOT NULL DEFAULT true,
        created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
        expires_at timestamptz NOT NULL DEFAULT now()+interval '1 hour',
        FOREIGN KEY(scope_id,source_id) REFERENCES source_scopes(id,source_id))""")
    op.execute("CREATE INDEX import_jobs_queue ON import_jobs(state,created_at)")
    op.execute("CREATE INDEX import_jobs_expiry ON import_jobs(expires_at) WHERE cleanup_pending")
    op.execute("""CREATE TABLE import_confirmations (
        job_id uuid PRIMARY KEY REFERENCES import_jobs(id),
        token text NOT NULL CHECK(token ~ '^[0-9a-f]{64}$'),
        allow_shrink boolean NOT NULL,
        choices jsonb NOT NULL CHECK(jsonb_typeof(choices)='object' AND octet_length(choices::text)<=524288))""")

def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
