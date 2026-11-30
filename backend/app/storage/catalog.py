"""Single path and lifecycle catalog for application and infrastructure."""
from dataclasses import dataclass
from types import MappingProxyType

MIB = 1024**2
HOUR = 3600

@dataclass(frozen=True)
class Category:
    path: str
    owner: str
    kind: str
    measurement: str
    object_limit: int | None
    pool_limit: int | None
    ttl: int | None
    protection: str
    cleanup: str
    backup: str

CATEGORIES = MappingProxyType({
    "uploads": Category("temporary/uploads", "imports", "temporary", "registry+tree", 20*MIB, 128*MIB, HOUR, "lease", "managed", "exclude"),
    "import": Category("temporary/import", "imports", "temporary", "registry+tree", 256*MIB, 512*MIB, HOUR, "lease", "managed", "exclude"),
    "exports": Category("temporary/exports", "exports", "temporary", "registry+tree", 256*MIB, 512*MIB, HOUR, "lease", "managed", "exclude"),
    "cache": Category("app/cache", "app", "reproducible", "registry+tree", 128*MIB, 128*MIB, 7*24*HOUR, "lease", "managed", "exclude"),
    "attachments": Category("app/attachments", "app", "disabled", "tree", 0, 0, None, "always", "never", "future ADR"),
    "updater": Category("temporary/updater", "host updater", "temporary", "tree", None, None, 24*HOUR, "host lease", "updater only", "exclude"),
    "postgres": Category("infrastructure/postgres/data", "postgres", "persistent", "tree+SQL", None, None, None, "always", "postgres only", "logical dump"),
    "caddy": Category("infrastructure/caddy", "caddy", "infrastructure", "tree", None, None, None, "always", "caddy only", "protected"),
    "scheduled": Category("backups/scheduled", "host backup", "persistent", "tree", None, None, None, "last verified", "retention only", "external copy"),
    "pre_update": Category("backups/pre-update", "host backup", "persistent", "tree", None, None, None, "rollback", "retention only", "external copy"),
    "logs": Category("logs", "host/app", "infrastructure", "tree", 50*MIB, 50*MIB, 7*24*HOUR, "rotation", "rotation only", "exclude"),
    "system": Category("system", "host", "infrastructure", "tree", None, None, None, "journal", "bounded retention", "required config"),
})
TEMPORARY_POOL = 512*MIB
MANAGED = tuple(k for k, v in CATEGORIES.items() if v.cleanup == "managed")

# Additional operational headroom for PostgreSQL, separate from OS protection.
# 30 connections * 64 MiB per backend temp + 512 MiB WAL working margin +
# 256 MiB catalog/index/checkpoint allowance, rounded up. Not a WAL hard cap.
PG_OPERATIONAL_HEADROOM = 3*1024*MIB
