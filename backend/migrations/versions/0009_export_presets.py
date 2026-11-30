"""Saved configuration only, never exported content."""
from alembic import op
revision="0009_export_presets"
down_revision="0008_accounts"
branch_labels=None
depends_on=None
def upgrade():
    op.execute("""CREATE TABLE export_presets(
       id uuid PRIMARY KEY, actor text NOT NULL CHECK(length(actor) BETWEEN 1 AND 200),
       name text NOT NULL CHECK(length(name) BETWEEN 1 AND 200),
       shared boolean NOT NULL, scope_id uuid NOT NULL REFERENCES source_scopes(id),
       config jsonb NOT NULL CHECK(jsonb_typeof(config)='object' AND octet_length(config::text)<=65536),
       schema_version integer NOT NULL DEFAULT 1 CHECK(schema_version>0),
       revision bigint NOT NULL DEFAULT 1 CHECK(revision>0), updated_at timestamptz NOT NULL DEFAULT now(),
       UNIQUE(actor,scope_id,name))""")
    op.execute("CREATE INDEX export_presets_scope ON export_presets(scope_id,shared,actor)")
def downgrade():raise RuntimeError("destructive downgrade is not supported")
