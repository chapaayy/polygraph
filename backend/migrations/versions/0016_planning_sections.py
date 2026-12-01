"""Add independent planning dates and bounded production section settings."""
from alembic import op
revision="0016_planning_sections"
down_revision="0015_backup_control_constraints"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("ALTER TABLE product_local_state ADD COLUMN agreed_date date, ADD COLUMN actual_date date")
    # Old immutable history intentionally has no new nullable keys. Normalize
    # only those two absent keys; retain exact audit comparison for all others.
    op.execute("""CREATE OR REPLACE FUNCTION data_local_audit_guard() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF NOT EXISTS(SELECT 1 FROM product_local_history h WHERE h.product_id=NEW.product_id
             AND h.revision=NEW.revision
             AND (jsonb_build_object('agreed_date',NULL,'actual_date',NULL)||h.state)=to_jsonb(NEW)-'product_id'-'revision')
        THEN RAISE EXCEPTION 'local revision requires matching audit' USING ERRCODE='55000'; END IF;
        RETURN NEW;
      END $$""")
    op.execute("""CREATE TABLE production_section_settings(
        singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
        revision bigint NOT NULL CHECK(revision>0),
        config jsonb NOT NULL CHECK(jsonb_typeof(config)='array' AND octet_length(config::text)<=262144),
        actor text NOT NULL CHECK(length(actor) BETWEEN 1 AND 200),
        updated_at timestamptz NOT NULL DEFAULT now())""")

def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
