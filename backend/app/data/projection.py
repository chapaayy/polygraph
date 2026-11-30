"""Build immutable projections using explicit mappings, never guess operation IDs.

Stage 2 provides persistence and replay. Stage 3 will decide which mapping is
safe and whether a snapshot may become current.
"""
from uuid import uuid4
from .codec import canonical,text
from .snapshots import uuid
from .write import admitted

def optional_text(v,limit=300):
    return None if v is None else text(v,limit)

class ProjectionStore:
    def __init__(self,manager):
        self.manager=manager

    def build(self,snapshot,*,rule,mappings):
        """One mapping per mapped source row; unmapped rows remain raw facts.

        Required: sheet_no,row_no,order_key,product_key. Optional explicit
        operation_key (never infer it from label), label/status/next text.
        No absent/completed inference, no activation, no manual-state writes.
        """
        snapshot=uuid(snapshot)
        version,normalized,payload=self._validate(rule,mappings)
        with admitted(self.manager,payload,len(normalized)) as (conn,check):
            return self._build(conn,check,snapshot,version,normalized)

    def _validate(self,rule,mappings):
        if type(rule) is not dict or set(rule)!={"name","normalization_version","matching_version","status_version"}:
            raise ValueError("rule version fields")
        fields=("name","normalization_version","matching_version","status_version")
        version=tuple(text(rule[k],100,empty=False) for k in fields)
        normalized=[]
        seen=set()
        payload=len(canonical(rule))
        required={"sheet_no","row_no","order_key","product_key"}
        optional={"operation_key","operation_label","source_status","next_operation"}
        for row in mappings:
            if type(row) is not dict or not required<=set(row) or set(row)-required-optional:
                raise ValueError("mapping fields")
            pos=(row["sheet_no"],row["row_no"])
            if any(type(x) is not int or x<=0 for x in pos) or pos in seen:
                raise ValueError("duplicate or invalid source coordinate")
            seen.add(pos)
            clean={**row,"order_key":text(row["order_key"],300,empty=False),
                   "product_key":text(row["product_key"],300,empty=False)}
            for key in optional:
                clean[key]=optional_text(row.get(key))
            if clean["operation_key"]=="": raise ValueError("empty operation key")
            payload+=len(canonical(clean))
            if len(normalized)>=10_000 or payload>8*1024**2: raise ValueError("projection limit")
            normalized.append(clean)
        return version,normalized,payload

    def _build(self,conn,check,snapshot,version,normalized):
        projection=uuid4()
        source=conn.execute("""SELECT s.source_id,s.scope_id,s.composition_id,i.accepted_at
            FROM source_snapshots s JOIN imports i ON i.id=s.import_id WHERE s.id=%s""",(snapshot,)).fetchone()
        if not source: raise KeyError("snapshot not found")
        sid,scope,cid,at=(source[k] for k in ("source_id","scope_id","composition_id","accepted_at"))
        rule_id=conn.execute("""SELECT id FROM rule_versions WHERE name=%s AND normalization_version=%s
                    AND matching_version=%s AND status_version=%s""",version).fetchone()
        if rule_id is None:
            rid=uuid4()
            conn.execute("INSERT INTO rule_versions(id,name,normalization_version,matching_version,status_version) VALUES(%s,%s,%s,%s,%s)",(rid,*version))
        else: rid=rule_id["id"]
        conn.execute("""INSERT INTO projection_versions(id,snapshot_id,source_id,composition_id,scope_id,rule_version_id)
            VALUES(%s,%s,%s,%s,%s,%s)""",(projection,snapshot,sid,cid,scope,rid))
        raw={(r["sheet_no"],r["row_no"]):r["row_version_id"] for r in conn.execute(
            "SELECT sheet_no,row_no,row_version_id FROM snapshot_membership WHERE composition_id=%s",(cid,))}
        orders={};products={};operations={};present=set()
        for index,row in enumerate(normalized):
            pos=(row["sheet_no"],row["row_no"])
            if pos not in raw: raise ValueError("mapping refers to nonexistent raw row")
            ok=row["order_key"]
            if ok not in orders:
                found=conn.execute("SELECT id FROM orders WHERE source_id=%s AND external_key=%s",(sid,ok)).fetchone()
                oid=found["id"] if found else uuid4()
                if not found: conn.execute("INSERT INTO orders(id,source_id,external_key) VALUES(%s,%s,%s)",(oid,sid,ok))
                orders[ok]=oid
            oid=orders[ok];pk=(oid,row["product_key"])
            if pk not in products:
                found=conn.execute("SELECT id FROM products WHERE source_id=%s AND order_id=%s AND external_key=%s",(sid,*pk)).fetchone()
                pid=found["id"] if found else uuid4()
                if not found: conn.execute("INSERT INTO products(id,source_id,order_id,external_key) VALUES(%s,%s,%s,%s)",(pid,sid,*pk))
                products[pk]=pid
            pid=products[pk];operation=None
            if row["operation_key"] is not None:
                key=(pid,row["operation_key"])
                if key not in operations:
                    found=conn.execute("SELECT id FROM operations WHERE product_id=%s AND external_key=%s",key).fetchone()
                    operation=found["id"] if found else uuid4()
                    if not found: conn.execute("INSERT INTO operations(id,product_id,external_key) VALUES(%s,%s,%s)",(operation,*key))
                    operations[key]=operation
                operation=operations[key]
            conn.execute("""INSERT INTO operation_observations(projection_id,source_id,composition_id,sheet_no,row_no,row_version_id,
                product_id,operation_id,operation_label,source_status,next_operation) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (projection,sid,cid,*pos,raw[pos],pid,operation,row["operation_label"],row["source_status"],row["next_operation"]))
            if pid not in present:
                # First seen among earlier/equal accepted observations in this scope;
                # source event time is not inferred. No absence semantics yet.
                prior=conn.execute("""SELECT min(pp.first_seen) AS first FROM projection_presence pp
                    JOIN projection_versions pv ON pv.id=pp.projection_id
                    WHERE pv.sealed AND pv.scope_id=%s AND pp.product_id=%s AND pp.presence='present'
                    AND pp.last_seen<=%s""",(scope,pid,at)).fetchone()["first"]
                conn.execute("""INSERT INTO projection_presence(projection_id,source_id,composition_id,product_id,presence,first_seen,last_seen)
                    VALUES(%s,%s,%s,%s,'present',%s,%s)""",(projection,sid,cid,pid,prior or at,at))
                present.add(pid)
            if index%64==0: check()
        conn.execute("UPDATE projection_versions SET sealed=true WHERE id=%s",(projection,))
        return projection
