"""Additional integrity for sealing and local-state audit."""
from alembic import op

revision="0003_data_integrity"
down_revision="0002_data"
branch_labels=None
depends_on=None

def upgrade():
    # Validate any existing records before strengthening the schema. Never
    # fabricate a missing history entry or rewrite an accepted snapshot.
    op.execute("""DO $$ BEGIN
      IF EXISTS(SELECT 1 FROM snapshot_compositions c WHERE c.sealed AND c.row_count<>
                  (SELECT count(*) FROM snapshot_membership m WHERE m.composition_id=c.id))
         OR EXISTS(SELECT 1 FROM product_local_state s WHERE NOT EXISTS(
           SELECT 1 FROM product_local_history h WHERE h.product_id=s.product_id AND h.revision=s.revision
           AND h.state=to_jsonb(s)-'product_id'-'revision'))
      THEN RAISE EXCEPTION 'existing data integrity violation'; END IF;
    END $$""")
    op.execute("""CREATE FUNCTION data_new_unsealed() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN IF NEW.sealed THEN RAISE EXCEPTION 'new version must be unsealed' USING ERRCODE='55000'; END IF;
      RETURN NEW; END $$""")
    for table in ("snapshot_compositions","projection_versions"):
        op.execute(f"CREATE TRIGGER new_unsealed BEFORE INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION data_new_unsealed()")
    op.execute("""CREATE FUNCTION data_local_revision_guard() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF TG_OP='DELETE' THEN RAISE EXCEPTION 'local state cannot be deleted' USING ERRCODE='55000'; END IF;
        IF TG_OP='INSERT' AND NEW.revision=1 THEN RETURN NEW; END IF;
        IF TG_OP='UPDATE' AND NEW.product_id=OLD.product_id AND NEW.revision=OLD.revision+1 THEN RETURN NEW; END IF;
        RAISE EXCEPTION 'invalid local state revision' USING ERRCODE='55000';
      END $$""")
    op.execute("""CREATE TRIGGER local_revision_guard BEFORE INSERT OR UPDATE OR DELETE ON product_local_state
      FOR EACH ROW EXECUTE FUNCTION data_local_revision_guard()""")
    op.execute("""CREATE FUNCTION data_local_audit_guard() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF NOT EXISTS(SELECT 1 FROM product_local_history h WHERE h.product_id=NEW.product_id
             AND h.revision=NEW.revision AND h.state=to_jsonb(NEW)-'product_id'-'revision')
        THEN RAISE EXCEPTION 'local revision requires matching audit' USING ERRCODE='55000'; END IF;
        RETURN NEW;
      END $$""")
    op.execute("""CREATE CONSTRAINT TRIGGER local_audit_guard AFTER INSERT OR UPDATE ON product_local_state
      DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION data_local_audit_guard()""")

def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
