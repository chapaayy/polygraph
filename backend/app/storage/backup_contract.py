"""Shared bounded backup format and policy, no secret access."""
from uuid import UUID
from .catalog import MIB
MAX_DUMP=512*MIB
MAX_CONFIG=32*MIB
MAX_BUNDLE=MAX_DUMP+MAX_CONFIG+4*MIB
MAX_POOL=4*MAX_BUNDLE
MAX_FILES=2048
DEFAULT={"enabled":True,"hour_utc":2,"keep":3}
SECRET_NAMES=("db_password","pg_super_password","admin_hash","session_key")
EXCLUDED=("storage_objects","import_confirmations","import_jobs","storage_control","backup_control","update_control")
def policy(value):
    if type(value) is not dict or set(value)!=set(DEFAULT):raise ValueError("backup policy")
    if type(value["enabled"]) is not bool or type(value["hour_utc"]) is not int or not 0<=value["hour_utc"]<=23 or type(value["keep"]) is not int or not 1<=value["keep"]<=3:raise ValueError("backup policy range")
    return dict(value)
def backup_id(value):return str(UUID(str(value)))
