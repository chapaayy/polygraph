"""Bounded host control mailbox and manual cleanup receipts."""
from alembic import op
revision="0011_storage_admin"
down_revision="0010_rule_settings"
branch_labels=None
depends_on=None
def upgrade():
    op.execute("""CREATE TABLE storage_control (
       singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
       refresh_id uuid,refresh_at timestamptz,policy_id uuid,policy_config jsonb,
       policy_actor text,policy_at timestamptz,
       CHECK(policy_config IS NULL OR (jsonb_typeof(policy_config)='object' AND octet_length(policy_config::text)<=2048)))""")
    op.execute("INSERT INTO storage_control(singleton) VALUES(true)")
    op.execute("""CREATE TABLE storage_cleanup_events (
       id uuid PRIMARY KEY, actor text NOT NULL, category text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
       result jsonb NOT NULL CHECK(octet_length(result::text)<=4096))""")
def downgrade():raise RuntimeError("destructive downgrade is not supported")
