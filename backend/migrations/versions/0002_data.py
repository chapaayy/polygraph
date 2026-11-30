"""Immutable source facts, stable identities, derived versions, local changes."""
from alembic import op

revision="0002_data"
down_revision="0001_storage"
branch_labels=None
depends_on=None

def upgrade():
    for statement in (
        """CREATE TABLE sources (
            id uuid PRIMARY KEY, name text NOT NULL CHECK(length(name) BETWEEN 1 AND 200),
            created_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE TABLE source_scopes (
            id uuid PRIMARY KEY, source_id uuid NOT NULL REFERENCES sources(id),
            scope_key text NOT NULL CHECK(length(scope_key) BETWEEN 1 AND 200),
            UNIQUE(source_id,scope_key), UNIQUE(id,source_id))""",
        """CREATE TABLE source_schemas (
            id uuid PRIMARY KEY, source_id uuid NOT NULL REFERENCES sources(id),
            digest text NOT NULL CHECK(digest ~ '^[0-9a-f]{64}$'),
            layout jsonb NOT NULL CHECK(jsonb_typeof(layout)='object'),
            created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(id,source_id))""",
        """CREATE INDEX source_schemas_digest_idx ON source_schemas(source_id,digest)""",
        """CREATE TABLE source_row_versions (
            id uuid PRIMARY KEY, schema_id uuid NOT NULL REFERENCES source_schemas(id),
            sheet_no integer NOT NULL CHECK(sheet_no>0),
            digest text NOT NULL CHECK(digest ~ '^[0-9a-f]{64}$'),
            cells jsonb NOT NULL CHECK(jsonb_typeof(cells)='array'),
            UNIQUE(id,schema_id,sheet_no))""",
        """CREATE INDEX source_row_digest_idx ON source_row_versions(schema_id,sheet_no,digest)""",
        """CREATE TABLE snapshot_compositions (
            id uuid PRIMARY KEY, schema_id uuid NOT NULL REFERENCES source_schemas(id),
            order_digest text NOT NULL CHECK(order_digest ~ '^[0-9a-f]{64}$'),
            content_digest text NOT NULL CHECK(content_digest ~ '^[0-9a-f]{64}$'),
            row_count integer NOT NULL CHECK(row_count>=0),
            sealed boolean NOT NULL DEFAULT false, UNIQUE(id,schema_id))""",
        """CREATE INDEX snapshot_composition_digest_idx ON snapshot_compositions(schema_id,order_digest)""",
        """CREATE TABLE snapshot_membership (
            composition_id uuid NOT NULL, schema_id uuid NOT NULL,
            sheet_no integer NOT NULL CHECK(sheet_no>0),
            row_no integer NOT NULL CHECK(row_no>0), row_version_id uuid NOT NULL,
            PRIMARY KEY(composition_id,sheet_no,row_no),
            UNIQUE(composition_id,sheet_no,row_no,row_version_id),
            FOREIGN KEY(composition_id,schema_id) REFERENCES snapshot_compositions(id,schema_id),
            FOREIGN KEY(row_version_id,schema_id,sheet_no) REFERENCES source_row_versions(id,schema_id,sheet_no))""",
        """CREATE TABLE imports (
            id uuid PRIMARY KEY, source_id uuid NOT NULL, scope_id uuid NOT NULL,
            filename text NOT NULL CHECK(length(filename) BETWEEN 1 AND 255),
            file_digest text NOT NULL CHECK(file_digest ~ '^[0-9a-f]{64}$'),
            actor text NOT NULL CHECK(length(actor) BETWEEN 1 AND 200),
            source_version text CHECK(length(source_version)<=200),
            source_at timestamptz, coverage text NOT NULL CHECK(coverage IN ('complete','partial','unknown')),
            parser_version text NOT NULL CHECK(length(parser_version) BETWEEN 1 AND 100),
            mapping_version text NOT NULL CHECK(length(mapping_version) BETWEEN 1 AND 100),
            accepted_at timestamptz NOT NULL DEFAULT now(),
            FOREIGN KEY(scope_id,source_id) REFERENCES source_scopes(id,source_id),
            UNIQUE(id,source_id,scope_id))""",
        """CREATE TABLE source_snapshots (
            id uuid PRIMARY KEY, import_id uuid NOT NULL UNIQUE,
            source_id uuid NOT NULL, scope_id uuid NOT NULL,
            schema_id uuid NOT NULL, composition_id uuid NOT NULL,
            FOREIGN KEY(import_id,source_id,scope_id) REFERENCES imports(id,source_id,scope_id),
            FOREIGN KEY(schema_id,source_id) REFERENCES source_schemas(id,source_id),
            FOREIGN KEY(composition_id,schema_id) REFERENCES snapshot_compositions(id,schema_id),
            UNIQUE(id,source_id), UNIQUE(id,composition_id), UNIQUE(id,source_id,scope_id))""",
        """CREATE INDEX source_snapshots_scope_idx ON source_snapshots(scope_id,import_id)""",
        """CREATE FUNCTION data_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'immutable data: %',TG_TABLE_NAME USING ERRCODE='55000'; END $$""",
        """CREATE FUNCTION data_composition_guard() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF TG_OP='UPDATE' AND NOT OLD.sealed AND NEW.sealed
                 AND (to_jsonb(OLD)-'sealed')=(to_jsonb(NEW)-'sealed')
                 AND NEW.row_count=(SELECT count(*) FROM snapshot_membership WHERE composition_id=OLD.id)
              THEN RETURN NEW; END IF;
              RAISE EXCEPTION 'invalid composition mutation' USING ERRCODE='55000';
            END $$""",
        """CREATE TRIGGER composition_guard BEFORE UPDATE OR DELETE ON snapshot_compositions
            FOR EACH ROW EXECUTE FUNCTION data_composition_guard()""",
        """CREATE FUNCTION data_membership_guard() RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE is_sealed boolean;
            BEGIN
              SELECT sealed INTO is_sealed FROM snapshot_compositions WHERE id=NEW.composition_id FOR UPDATE;
              IF is_sealed IS DISTINCT FROM false THEN
                RAISE EXCEPTION 'composition is sealed or missing' USING ERRCODE='55000';
              END IF; RETURN NEW;
            END $$""",
        """CREATE TRIGGER membership_insert_guard BEFORE INSERT ON snapshot_membership
            FOR EACH ROW EXECUTE FUNCTION data_membership_guard()""",
        """CREATE FUNCTION data_snapshot_guard() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF NOT EXISTS(SELECT 1 FROM snapshot_compositions WHERE id=NEW.composition_id AND sealed)
              THEN RAISE EXCEPTION 'unsealed composition' USING ERRCODE='55000'; END IF;
              RETURN NEW;
            END $$""",
        """CREATE TRIGGER snapshot_insert_guard BEFORE INSERT ON source_snapshots
            FOR EACH ROW EXECUTE FUNCTION data_snapshot_guard()""",
        # Stable identities have no FK to a rebuildable projection.
        """CREATE TABLE orders (
            id uuid PRIMARY KEY, source_id uuid NOT NULL REFERENCES sources(id),
            external_key text NOT NULL CHECK(length(external_key) BETWEEN 1 AND 300),
            UNIQUE(source_id,external_key), UNIQUE(id,source_id))""",
        """CREATE TABLE products (
            id uuid PRIMARY KEY, source_id uuid NOT NULL, order_id uuid NOT NULL,
            external_key text NOT NULL CHECK(length(external_key) BETWEEN 1 AND 300),
            FOREIGN KEY(order_id,source_id) REFERENCES orders(id,source_id),
            UNIQUE(source_id,order_id,external_key), UNIQUE(id,source_id))""",
        """CREATE TABLE operations (
            id uuid PRIMARY KEY, product_id uuid NOT NULL REFERENCES products(id),
            external_key text NOT NULL CHECK(length(external_key) BETWEEN 1 AND 300),
            UNIQUE(product_id,external_key), UNIQUE(id,product_id))""",
        """CREATE TABLE rule_versions (
            id uuid PRIMARY KEY, name text NOT NULL CHECK(length(name) BETWEEN 1 AND 100),
            normalization_version text NOT NULL, matching_version text NOT NULL,
            status_version text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE(name,normalization_version,matching_version,status_version))""",
        """CREATE TABLE projection_versions (
            id uuid PRIMARY KEY, snapshot_id uuid NOT NULL, source_id uuid NOT NULL,
            composition_id uuid NOT NULL, scope_id uuid NOT NULL,
            rule_version_id uuid NOT NULL REFERENCES rule_versions(id),
            created_at timestamptz NOT NULL DEFAULT now(), sealed boolean NOT NULL DEFAULT false,
            FOREIGN KEY(snapshot_id,source_id,scope_id) REFERENCES source_snapshots(id,source_id,scope_id),
            FOREIGN KEY(snapshot_id,composition_id) REFERENCES source_snapshots(id,composition_id),
            UNIQUE(id,source_id,composition_id), UNIQUE(id,scope_id))""",
        """CREATE TABLE operation_observations (
            projection_id uuid NOT NULL, source_id uuid NOT NULL, composition_id uuid NOT NULL,
            sheet_no integer NOT NULL, row_no integer NOT NULL, row_version_id uuid NOT NULL,
            product_id uuid NOT NULL, operation_id uuid, operation_label text,
            source_status text, next_operation text,
            PRIMARY KEY(projection_id,sheet_no,row_no),
            FOREIGN KEY(projection_id,source_id,composition_id) REFERENCES projection_versions(id,source_id,composition_id),
            FOREIGN KEY(composition_id,sheet_no,row_no,row_version_id) REFERENCES snapshot_membership(composition_id,sheet_no,row_no,row_version_id),
            FOREIGN KEY(product_id,source_id) REFERENCES products(id,source_id),
            FOREIGN KEY(operation_id,product_id) REFERENCES operations(id,product_id))""",
        """CREATE INDEX observations_product_idx ON operation_observations(product_id,projection_id)""",
        """CREATE TABLE projection_presence (
            projection_id uuid NOT NULL, source_id uuid NOT NULL, composition_id uuid NOT NULL,
            product_id uuid NOT NULL, presence text NOT NULL CHECK(presence IN ('present','absent','unknown')),
            first_seen timestamptz NOT NULL, last_seen timestamptz NOT NULL CHECK(last_seen>=first_seen),
            PRIMARY KEY(projection_id,product_id),
            FOREIGN KEY(projection_id,source_id,composition_id) REFERENCES projection_versions(id,source_id,composition_id),
            FOREIGN KEY(product_id,source_id) REFERENCES products(id,source_id))""",
        """CREATE FUNCTION data_projection_guard() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
              IF TG_OP='UPDATE' AND NOT OLD.sealed AND NEW.sealed
                 AND (to_jsonb(OLD)-'sealed')=(to_jsonb(NEW)-'sealed')
              THEN RETURN NEW; END IF;
              RAISE EXCEPTION 'invalid projection mutation' USING ERRCODE='55000';
            END $$""",
        """CREATE TRIGGER projection_guard BEFORE UPDATE OR DELETE ON projection_versions
            FOR EACH ROW EXECUTE FUNCTION data_projection_guard()""",
        """CREATE FUNCTION data_projection_child_guard() RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE is_sealed boolean;
            BEGIN SELECT sealed INTO is_sealed FROM projection_versions WHERE id=NEW.projection_id FOR UPDATE;
              IF is_sealed IS DISTINCT FROM false THEN RAISE EXCEPTION 'projection sealed or missing' USING ERRCODE='55000'; END IF;
              RETURN NEW;
            END $$""",
        """CREATE TRIGGER observation_insert_guard BEFORE INSERT ON operation_observations
            FOR EACH ROW EXECUTE FUNCTION data_projection_child_guard()""",
        """CREATE TRIGGER presence_insert_guard BEFORE INSERT ON projection_presence
            FOR EACH ROW EXECUTE FUNCTION data_projection_child_guard()""",
        """CREATE TABLE product_local_state (
            product_id uuid PRIMARY KEY REFERENCES products(id),
            revision bigint NOT NULL CHECK(revision>0),
            plan_kind text NOT NULL CHECK(plan_kind IN ('unset','cleared','date','note')),
            plan_date date, plan_note text CHECK(length(plan_note)<=2000),
            priority integer, manual_status text CHECK(length(manual_status)<=100),
            assignment text CHECK(length(assignment)<=200),
            CHECK((plan_kind='date' AND plan_date IS NOT NULL AND plan_note IS NULL)
                  OR (plan_kind='note' AND plan_date IS NULL AND plan_note IS NOT NULL)
                  OR (plan_kind IN ('unset','cleared') AND plan_date IS NULL AND plan_note IS NULL)))""",
        """CREATE TABLE product_local_history (
            product_id uuid NOT NULL REFERENCES products(id), revision bigint NOT NULL,
            actor text NOT NULL CHECK(length(actor) BETWEEN 1 AND 200),
            state jsonb NOT NULL CHECK(jsonb_typeof(state)='object'),
            changed_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(product_id,revision))""",
        """CREATE TABLE product_comments (
            id uuid PRIMARY KEY, product_id uuid NOT NULL REFERENCES products(id),
            actor text NOT NULL CHECK(length(actor) BETWEEN 1 AND 200),
            body text NOT NULL CHECK(length(body) BETWEEN 1 AND 4000),
            created_at timestamptz NOT NULL DEFAULT now())""",
        """CREATE INDEX product_comments_product_idx ON product_comments(product_id,created_at)""",
        """CREATE TABLE change_events (
            id uuid PRIMARY KEY, product_id uuid NOT NULL REFERENCES products(id),
            projection_id uuid NOT NULL REFERENCES projection_versions(id),
            kind text NOT NULL CHECK(length(kind) BETWEEN 1 AND 100),
            before_value jsonb, after_value jsonb, detected_at timestamptz NOT NULL DEFAULT now())""",
    ):
        op.execute(statement)
    # No UPDATE, DELETE, or TRUNCATE of accepted facts or append-only history.
    for table in ("sources","source_scopes","source_schemas","source_row_versions","snapshot_membership",
                  "imports","source_snapshots","orders","products","operations","rule_versions",
                  "operation_observations","projection_presence","product_local_history","product_comments","change_events"):
        op.execute(f"CREATE TRIGGER immutable_rows BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION data_immutable()")
    for table in ("sources","source_scopes","source_schemas","source_row_versions","snapshot_compositions",
                  "snapshot_membership","imports","source_snapshots","orders","products","operations","rule_versions",
                  "projection_versions","operation_observations","projection_presence","product_local_state",
                  "product_local_history","product_comments","change_events"):
        op.execute(f"CREATE TRIGGER immutable_truncate BEFORE TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION data_immutable()")

def downgrade():
    raise RuntimeError("destructive downgrade is not supported")
