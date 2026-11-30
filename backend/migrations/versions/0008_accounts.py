"""Named accounts; bootstrap administrator remains independently recoverable."""
from alembic import op
revision="0008_accounts"
down_revision="0007_production"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""CREATE TABLE users (
       id uuid PRIMARY KEY, username text NOT NULL UNIQUE CHECK(username ~ '^[a-z0-9._-]{3,64}$' AND username<>'admin'),
       display_name text NOT NULL CHECK(length(display_name) BETWEEN 1 AND 200),
       password_hash text NOT NULL CHECK(length(password_hash)=97),
       role text NOT NULL CHECK(role IN ('admin','planner','importer','viewer')),
       enabled boolean NOT NULL DEFAULT true, auth_revision bigint NOT NULL DEFAULT 1 CHECK(auth_revision>0),
       created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("""CREATE TABLE account_audit (
       id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id), actor text NOT NULL,
       revision bigint NOT NULL, role text NOT NULL, enabled boolean NOT NULL,
       password_changed boolean NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
       UNIQUE(user_id,revision))""")
    op.execute("CREATE TRIGGER immutable_rows BEFORE UPDATE OR DELETE ON account_audit FOR EACH ROW EXECUTE FUNCTION data_immutable()")
    op.execute("CREATE TRIGGER immutable_truncate BEFORE TRUNCATE ON account_audit FOR EACH STATEMENT EXECUTE FUNCTION data_immutable()")
def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
