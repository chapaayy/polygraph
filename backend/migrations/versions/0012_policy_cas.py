"""Prevent a restored or superseded host policy mailbox from replaying."""
from alembic import op
revision="0012_policy_cas"
down_revision="0011_storage_admin"
branch_labels=None
depends_on=None
def upgrade():
    op.execute("ALTER TABLE storage_control ADD COLUMN policy_expected_id uuid")
def downgrade():raise RuntimeError("destructive downgrade is not supported")
