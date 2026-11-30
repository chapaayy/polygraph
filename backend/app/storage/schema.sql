CREATE TABLE IF NOT EXISTS storage_objects (
 id uuid PRIMARY KEY,
 category text NOT NULL CHECK (category IN ('uploads','import','exports','cache')),
 task_id uuid NOT NULL,
 device bigint NOT NULL,
 inode bigint,
 logical_bytes bigint NOT NULL DEFAULT 0 CHECK (logical_bytes >= 0),
 allocated_bytes bigint NOT NULL DEFAULT 0 CHECK (allocated_bytes >= 0),
 max_logical bigint NOT NULL CHECK (max_logical > 0),
 remaining_bytes bigint NOT NULL CHECK (remaining_bytes >= 0),
 remaining_inodes integer NOT NULL CHECK (remaining_inodes BETWEEN 0 AND 1),
 state text NOT NULL CHECK (state IN ('reserved','staging','committed','deleting','cleanup_pending')),
 lease_id uuid NOT NULL,
 expires_at timestamptz NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 error_code text
);
CREATE INDEX IF NOT EXISTS storage_expiration_idx ON storage_objects(category, expires_at);
CREATE INDEX IF NOT EXISTS storage_device_idx ON storage_objects(device);
