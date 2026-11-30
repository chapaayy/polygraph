"""Read-model query functions and bounded per-account preferences."""
from alembic import op
revision="0007_production"
down_revision="0006_import_summary"
branch_labels=None
depends_on=None

def upgrade():
    op.execute("""CREATE FUNCTION production_cell(layout jsonb, sheet_no integer, cells jsonb, field_name text)
        RETURNS jsonb LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
        SELECT cells->(c.n::integer-1)
        FROM jsonb_array_elements(layout->'sheets'->(sheet_no-1)->'columns') WITH ORDINALITY AS c(value,n)
        WHERE c.value->'header'->>'kind'='text'
          AND btrim(c.value->'header'->>'value',E' \\t\\r\\n')=field_name
        LIMIT 1 $$""")
    op.execute("""CREATE FUNCTION production_value(cell jsonb) RETURNS text
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
        SELECT CASE WHEN cell->>'kind'='formula' THEN coalesce(cell->'cached'->>'value',cell->>'expression')
                    WHEN cell->>'kind' IN ('missing','blank') THEN NULL ELSE cell->>'value' END $$""")
    op.execute("""CREATE FUNCTION production_date(cell jsonb) RETURNS text
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
        SELECT CASE WHEN cell->>'kind' IN ('date','datetime') THEN left(cell->>'value',10) END $$""")
    op.execute("""CREATE TABLE user_preferences (
        actor text PRIMARY KEY CHECK(length(actor) BETWEEN 1 AND 200),
        revision bigint NOT NULL CHECK(revision>0),
        settings jsonb NOT NULL CHECK(jsonb_typeof(settings)='object' AND octet_length(settings::text)<=16384),
        updated_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("CREATE INDEX scope_product_presence_idx ON scope_product_state(scope_id,presence,product_id)")
    op.execute("CREATE INDEX change_events_product_time_idx ON change_events(product_id,detected_at DESC,id)")
def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
