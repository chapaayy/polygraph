"""Immutable scoped rule settings and activation journal."""
from alembic import op
revision="0010_rule_settings"
down_revision="0009_export_presets"
branch_labels=None
depends_on=None
def upgrade():
    op.execute("""CREATE TABLE rule_settings (
        id uuid PRIMARY KEY, scope_id uuid NOT NULL REFERENCES source_scopes(id),
        name text NOT NULL CHECK(length(name) BETWEEN 1 AND 100),
        config jsonb NOT NULL CHECK(jsonb_typeof(config)='object' AND octet_length(config::text)<=8192),
        actor text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE(scope_id,id), UNIQUE(scope_id,name))""")
    op.execute("""CREATE TABLE scope_rule_current (
        scope_id uuid PRIMARY KEY REFERENCES source_scopes(id), settings_id uuid,
        FOREIGN KEY(scope_id,settings_id) REFERENCES rule_settings(scope_id,id))""")
    op.execute("""CREATE TABLE rule_activations (
        id uuid PRIMARY KEY,scope_id uuid NOT NULL REFERENCES source_scopes(id),
        before_id uuid,after_id uuid,actor text NOT NULL,created_at timestamptz NOT NULL DEFAULT now(),
        revision bigint NOT NULL, snapshot_id uuid NOT NULL REFERENCES source_snapshots(id),
        projection_map jsonb NOT NULL CHECK(octet_length(projection_map::text)<=16384),
        FOREIGN KEY(scope_id,before_id) REFERENCES rule_settings(scope_id,id),
        FOREIGN KEY(scope_id,after_id) REFERENCES rule_settings(scope_id,id),UNIQUE(scope_id,revision))""")
    for t in ("rule_settings","rule_activations"):
        op.execute(f"CREATE TRIGGER immutable_rows BEFORE UPDATE OR DELETE ON {t} FOR EACH ROW EXECUTE FUNCTION data_immutable()")
        op.execute(f"CREATE TRIGGER immutable_truncate BEFORE TRUNCATE ON {t} FOR EACH STATEMENT EXECUTE FUNCTION data_immutable()")
    op.execute("CREATE INDEX projection_snapshot_rule_idx ON projection_versions(snapshot_id,rule_version_id) WHERE sealed")
def downgrade():raise RuntimeError("destructive downgrade is not supported")
