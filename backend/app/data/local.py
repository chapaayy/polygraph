"""Local changes independent of snapshots and rebuildable projections."""
from datetime import date
from uuid import uuid4
from psycopg.types.json import Jsonb
from .codec import canonical,text
from .snapshots import uuid
from .write import admitted

class RevisionConflict(RuntimeError):
    pass

class LocalStore:
    def __init__(self,manager):
        self.manager=manager

    def set_state(self,product,*,expected_revision,actor,plan_kind,plan_date=None,plan_note=None,
                  priority=None,manual_status=None,assignment=None):
        product=uuid(product)
        text(actor,200,empty=False)
        if type(expected_revision) is not int or expected_revision<0: raise ValueError("revision")
        if plan_kind not in ("unset","cleared","date","note"): raise ValueError("plan kind")
        if plan_kind=="date":
            if type(plan_date) is not date or plan_note is not None: raise ValueError("exact date required")
        elif plan_kind=="note":
            if plan_date is not None: raise ValueError("note cannot have exact date")
            text(plan_note,2000,empty=False)
        elif plan_date is not None or plan_note is not None: raise ValueError("unexpected plan value")
        if priority is not None and (type(priority) is not int or not -(2**31)<=priority<2**31):
            raise ValueError("priority")
        if manual_status is not None: text(manual_status,100)
        if assignment is not None: text(assignment,200)
        values=(plan_kind,plan_date,plan_note,priority,manual_status,assignment)
        state=dict(zip(("plan_kind","plan_date","plan_note","priority","manual_status","assignment"),values))
        state["plan_date"]=plan_date.isoformat() if plan_date else None
        with admitted(self.manager,len(canonical(state))+768,2) as (conn,check):
            # A stable product row serializes first creation as well as updates.
            if not conn.execute("SELECT id FROM products WHERE id=%s FOR UPDATE",(product,)).fetchone():
                raise KeyError("product not found")
            current=conn.execute("SELECT * FROM product_local_state WHERE product_id=%s FOR UPDATE",(product,)).fetchone()
            actual=current["revision"] if current else 0
            if actual!=expected_revision: raise RevisionConflict("local state revision changed")
            revision=actual+1
            if current:
                # The legacy whole-state API does not edit these independent dates.
                for k in ("agreed_date","actual_date"):
                    if current.get(k) is not None:state[k]=current[k].isoformat()
            if current:
                conn.execute("""UPDATE product_local_state SET revision=%s,plan_kind=%s,plan_date=%s,plan_note=%s,
                    priority=%s,manual_status=%s,assignment=%s WHERE product_id=%s""",(revision,*values,product))
            else:
                conn.execute("""INSERT INTO product_local_state(product_id,revision,plan_kind,plan_date,plan_note,priority,manual_status,assignment)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",(product,revision,*values))
            conn.execute("INSERT INTO product_local_history(product_id,revision,actor,state) VALUES(%s,%s,%s,%s)",
                         (product,revision,actor,Jsonb(state)))
        return revision

    def comment(self,product,actor,body):
        product=uuid(product)
        text(actor,200,empty=False);text(body,4000,empty=False)
        oid=uuid4()
        with admitted(self.manager,len(body.encode("utf-8"))+512,1) as (conn,check):
            conn.execute("INSERT INTO product_comments(id,product_id,actor,body) VALUES(%s,%s,%s,%s)",(oid,product,actor,body))
        return oid
