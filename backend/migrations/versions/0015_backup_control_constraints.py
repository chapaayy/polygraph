"""Constrain operational backup mailbox, no business data modification."""
from alembic import op
revision="0015_backup_control_constraints"
down_revision="0014_update"
branch_labels=None
depends_on=None
def upgrade():
    op.execute("ALTER TABLE backup_control ADD CONSTRAINT backup_actor_length CHECK(length(actor)<=200)")
    op.execute("""ALTER TABLE backup_control ADD CONSTRAINT backup_request_shape CHECK(
        (request_id IS NULL AND action IS NULL AND backup_id IS NULL AND actor IS NULL AND requested_at IS NULL)
        OR (request_id IS NOT NULL AND action IS NOT NULL AND actor IS NOT NULL AND requested_at IS NOT NULL))""")
def downgrade():raise RuntimeError("destructive downgrade is not supported")
