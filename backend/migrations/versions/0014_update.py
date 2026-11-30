"""Single bounded updater request; technical requests never restored."""
from alembic import op
revision="0014_update"
down_revision="0013_backup"
branch_labels=None
depends_on=None
def upgrade():
    op.execute("""CREATE TABLE update_control (
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        request_id uuid,action text CHECK(action IN ('check','apply')),
        release text CHECK(release ~ '^[0-9a-f]{40}$'),
        actor text CHECK(length(actor)<=200),requested_at timestamptz,
        CHECK(action IS NULL OR action='check' AND release IS NULL OR action='apply' AND release IS NOT NULL))""")
    op.execute("INSERT INTO update_control(singleton) VALUES(true)")
def downgrade():raise RuntimeError("destructive downgrade is not supported")
