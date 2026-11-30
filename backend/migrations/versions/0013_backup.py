"""Persistent backup policy and bounded one-request operational mailbox."""
from alembic import op
revision="0013_backup"
down_revision="0012_policy_cas"
branch_labels=None
depends_on=None
def upgrade():
    op.execute("""CREATE TABLE backup_policy (
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        revision bigint NOT NULL DEFAULT 0,enabled boolean NOT NULL DEFAULT true,
        hour_utc integer NOT NULL DEFAULT 2 CHECK(hour_utc BETWEEN 0 AND 23),
        keep integer NOT NULL DEFAULT 3 CHECK(keep BETWEEN 1 AND 3))""")
    op.execute("INSERT INTO backup_policy(singleton) VALUES(true)")
    op.execute("""CREATE TABLE backup_control (
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        request_id uuid,action text CHECK(action IN ('create','verify')),
        backup_id uuid, actor text,requested_at timestamptz,
        CHECK(action IS NULL OR action='create' AND backup_id IS NULL OR action='verify' AND backup_id IS NOT NULL))""")
    op.execute("INSERT INTO backup_control(singleton) VALUES(true)")
def downgrade():raise RuntimeError("destructive downgrade is not supported")
