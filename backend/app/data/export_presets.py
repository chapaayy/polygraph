"""Personal/shared export configurations, bounded and revision checked."""
from uuid import uuid4
from psycopg.types.json import Jsonb
from .export import normalize_config,ExportStore,presets
from .codec import canonical,text
from .snapshots import uuid
from .write import admitted
from .local import RevisionConflict

def list_presets(manager,scope,actor):
    scope=uuid(scope)
    with ExportStore(manager).production.read() as conn:
        return presets()+conn.execute("""SELECT id,name,actor,shared,revision,config,schema_version FROM export_presets
            WHERE scope_id=%s AND (shared OR actor=%s) ORDER BY shared DESC,name,id LIMIT 1000""",(scope,actor)).fetchall()

def save_preset(manager,scope,actor,is_admin,*,name,shared,config,uid=None,revision=0):
    scope=uuid(scope);text(actor,200,empty=False);text(name,200,empty=False)
    if type(shared) is not bool or type(revision) is not int or revision<0:raise ValueError("preset")
    if shared and not is_admin:raise PermissionError("shared_preset_admin")
    c=normalize_config(config,ExportStore(manager).columns(scope))
    # Selections are one-off, not stored as hidden sets of product IDs.
    c={**c,"selected":None}
    size=len(canonical(c))
    if size>32768:raise ValueError("preset size")
    with admitted(manager,size+1024,1) as (conn,check):
        if uid is None:
            if revision!=0:raise ValueError("new preset revision")
            if conn.execute("SELECT count(*) n FROM export_presets").fetchone()["n"]>=1000:raise ValueError("preset limit")
            uid=uuid4()
            conn.execute("INSERT INTO export_presets(id,actor,name,shared,scope_id,config) VALUES(%s,%s,%s,%s,%s,%s)",
                         (uid,actor,name,shared,scope,Jsonb(c)))
            revision=1
        else:
            uid=uuid(uid)
            row=conn.execute("SELECT * FROM export_presets WHERE id=%s AND scope_id=%s FOR UPDATE",(uid,scope)).fetchone()
            if not row:raise KeyError("preset")
            if row["actor"]!=actor and not (row["shared"] and is_admin):raise PermissionError("preset owner")
            if row["shared"] and not is_admin:raise PermissionError("shared_preset_admin")
            if row["revision"]!=revision:raise RevisionConflict("preset_changed")
            revision+=1
            conn.execute("UPDATE export_presets SET name=%s,shared=%s,config=%s,revision=%s,updated_at=now() WHERE id=%s",
                         (name,shared,Jsonb(c),revision,uid))
    return {"id":uid,"revision":revision}

def delete_preset(manager,scope,actor,is_admin,uid,revision):
    with admitted(manager,1024,1) as (conn,check):
        row=conn.execute("SELECT * FROM export_presets WHERE id=%s AND scope_id=%s FOR UPDATE",(uuid(uid),uuid(scope))).fetchone()
        if not row:raise KeyError("preset")
        if row["actor"]!=actor and not (row["shared"] and is_admin) or row["shared"] and not is_admin:raise PermissionError("preset owner")
        if row["revision"]!=revision:raise RevisionConflict("preset_changed")
        conn.execute("DELETE FROM export_presets WHERE id=%s",(row["id"],))
    return {"deleted":True}
