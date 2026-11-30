"""Small explicit role presets, named users and revocable sessions."""
import re
from uuid import uuid4
import psycopg
from psycopg.rows import dict_row
from ..auth import password_hash,verify_password
from .codec import text
from .snapshots import uuid
from .write import admitted
from .local import RevisionConflict

ROLES={
    "admin":("read","plan","import","export","admin"),
    "planner":("read","plan","export"),
    "importer":("read","import","export"),
    "viewer":("read",),
}

def identity(username,display_name,role):
    if type(username) is not str or not re.fullmatch(r"[a-z0-9._-]{3,64}",username) or username=="admin":
        raise ValueError("username must be unique lowercase Latin text")
    text(display_name,200,empty=False)
    if role not in ROLES:raise ValueError("role")

def validate_password(password):
    if type(password) is not str or not 16<=len(password)<=256:raise ValueError("password length")
    return password_hash(password)

def principal(row):
    return {"id":str(row["id"]),"actor":row["username"],"display_name":row["display_name"],
            "role":row["role"],"permissions":list(ROLES[row["role"]])}

class Accounts:
    def __init__(self,manager):self.manager=manager
    def connect(self):
        return psycopg.connect(self.manager.dsn,connect_timeout=5,row_factory=dict_row,
               options="-c statement_timeout=10000")

    def authenticate(self,username,password,dummy_hash):
        with self.connect() as conn:
            row=conn.execute("SELECT * FROM users WHERE username=%s",(username,)).fetchone()
        valid=verify_password(password,row["password_hash"] if row else dummy_hash)
        return row if valid and row and row["enabled"] else None

    def session(self,user,revision):
        with self.connect() as conn:
            row=conn.execute("""SELECT id,username,display_name,role FROM users
                     WHERE id=%s AND auth_revision=%s AND enabled""",(uuid(user),revision)).fetchone()
        return principal(row) if row else None

    def list(self):
        with self.connect() as conn:
            return conn.execute("""SELECT id,username,display_name,role,enabled,auth_revision,created_at,updated_at
                 FROM users ORDER BY username LIMIT 500""").fetchall()

    def create(self,*,username,display_name,role,password,actor):
        identity(username,display_name,role);text(actor,200,empty=False)
        encoded=validate_password(password)
        uid=uuid4()
        with admitted(self.manager,2048,2) as (conn,check):
            if conn.execute("SELECT count(*) n FROM users").fetchone()["n"]>=500:raise ValueError("account limit")
            conn.execute("INSERT INTO users(id,username,display_name,role,password_hash) VALUES(%s,%s,%s,%s,%s)",
                         (uid,username,display_name,role,encoded))
            conn.execute("INSERT INTO account_audit(id,user_id,actor,revision,role,enabled,password_changed) VALUES(%s,%s,%s,1,%s,true,true)",
                         (uuid4(),uid,actor,role))
        return uid

    def update(self,uid,*,revision,display_name,role,enabled,password,actor):
        uid=uuid(uid);text(actor,200,empty=False);text(display_name,200,empty=False)
        if role not in ROLES or type(enabled) is not bool or type(revision) is not int or revision<1:raise ValueError("account values")
        encoded=validate_password(password) if password is not None else None
        with admitted(self.manager,2048,2) as (conn,check):
            old=conn.execute("SELECT * FROM users WHERE id=%s FOR UPDATE",(uid,)).fetchone()
            if not old:raise KeyError("account_not_found")
            if old["auth_revision"]!=revision:raise RevisionConflict("account_changed")
            conn.execute("""UPDATE users SET display_name=%s,role=%s,enabled=%s,password_hash=coalesce(%s,password_hash),
                    auth_revision=auth_revision+1,updated_at=now() WHERE id=%s""",(display_name,role,enabled,encoded,uid))
            conn.execute("""INSERT INTO account_audit(id,user_id,actor,revision,role,enabled,password_changed)
                    VALUES(%s,%s,%s,%s,%s,%s,%s)""",(uuid4(),uid,actor,revision+1,role,enabled,encoded is not None))
        return revision+1
