"""Preview and atomic application of a confirmed logical 1C snapshot.

All writes are under one admitted transaction; no active version is switched
by parsing, preview, or historical snapshot storage alone.
"""
from datetime import datetime, date, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from .codec import canonical, digest, prepare, text, MAX_ROWS, MAX_PAYLOAD
from .normalize import normalize, RULE, observed_fields
from .rule_settings import active,rule_for
from .snapshots import SnapshotStore,uuid,checksum
from .projection import ProjectionStore
from .write import admitted
from .xlsx import HEADERS,heading

class ImportConflict(RuntimeError):
    pass

class StalePreview(ImportConflict):
    pass

def grouped(rows):
    return sorted(canonical(x) for x in rows)

def raw_multiset(schema,rows):
    return canonical(schema),sorted((s,canonical(v)) for s,r,v in rows)

def old_fields(layout,sheet,cells):
    return observed_fields(layout,sheet,cells)

def changed_fields(before,after):
    keys=set().union(*(x.keys() for x in before+after))
    return sorted(k for k in keys if grouped([x.get(k) for x in before])!=grouped([x.get(k) for x in after]))

def metadata(source,scope,source_at,source_version,coverage,filename,actor,parsed):
    source,scope=uuid(source),uuid(scope)
    if not isinstance(source_at,datetime) or source_at.utcoffset() is None:
        raise ValueError("confirmed aware source timestamp required")
    source_at=source_at.astimezone(timezone.utc)
    if source_version is not None: text(source_version,200,empty=False)
    if coverage not in ("complete","partial","unknown"): raise ValueError("coverage")
    text(filename,255,empty=False);text(actor,200,empty=False)
    if "/" in filename or "\\" in filename: raise ValueError("filename, not path")
    checksum(parsed.file_digest)
    return source,scope,source_at,source_version,coverage,filename,actor

class SyncStore:
    def __init__(self,manager):
        self.manager=manager
        self.snapshots=SnapshotStore(manager)
        self.projections=ProjectionStore(manager)

    def _read_current(self,conn,source,scope):
        if not conn.execute("SELECT 1 FROM source_scopes WHERE id=%s AND source_id=%s",(scope,source)).fetchone():
            raise ValueError("source scope mismatch")
        return conn.execute("SELECT * FROM scope_current WHERE scope_id=%s",(scope,)).fetchone()

    def _preview(self,conn,parsed,meta,normalized,auto=False):
        source,scope,at,version,coverage,filename,actor=meta
        current=self._read_current(conn,source,scope)
        errors=list(normalized["errors"])
        products=normalized["products"]
        prior=conn.execute("""SELECT st.*,p.external_key,o.external_key AS order_key,
              coalesce(l.revision,0) AS local_revision,l.plan_kind,l.plan_date,l.plan_note
              FROM scope_product_state st JOIN products p ON p.id=st.product_id
              JOIN orders o ON o.id=p.order_id LEFT JOIN product_local_state l ON l.product_id=p.id
              WHERE st.scope_id=%s LIMIT 10001""",(scope,)).fetchall()
        if len(prior)>MAX_ROWS: raise ImportConflict("scope_size_limit")
        old={}
        for row in prior:
            if row["external_key"] in old: raise ImportConflict("existing_identity_conflict")
            old[row["external_key"]]=row
        existing=conn.execute("""SELECT p.id,p.external_key,o.external_key AS order_key,
              coalesce(l.revision,0) AS local_revision,l.plan_kind,l.plan_date,l.plan_note
              FROM products p JOIN orders o ON o.id=p.order_id
              LEFT JOIN product_local_state l ON l.product_id=p.id
              WHERE p.source_id=%s AND p.external_key=ANY(%s) LIMIT 10001""",(source,list(products))).fetchall()
        if len(existing)>MAX_ROWS: raise ImportConflict("identity_lookup_limit")
        global_ids={}
        for row in existing:
            key=row["external_key"]
            if key in global_ids or products[key]["order"]!=row["order_key"]:
                if len(errors)<100: errors.append({"code":"existing_product_order_conflict","product":key})
            global_ids[key]=row

        status="apply"
        if current:
            if at<current["source_at"]: status="older"
            elif at==current["source_at"] or (auto and at.astimezone(ZoneInfo("Europe/Samara")).date()==current["source_at"].astimezone(ZoneInfo("Europe/Samara")).date()):
                h=conn.execute("""SELECT s.composition_id,ss.layout FROM source_snapshots s
                      JOIN source_schemas ss ON ss.id=s.schema_id WHERE s.id=%s""",(current["snapshot_id"],)).fetchone()
                raw=conn.execute("""SELECT m.sheet_no,m.row_no,v.cells FROM snapshot_membership m
                     JOIN source_row_versions v ON v.id=m.row_version_id WHERE m.composition_id=%s
                     ORDER BY m.sheet_no,m.row_no""",(h["composition_id"],)).fetchall()
                same=raw_multiset(h["layout"],[(r["sheet_no"],r["row_no"],r["cells"]) for r in raw])==raw_multiset(parsed.schema,parsed.rows)
                if same and version==current["source_version"] and coverage==current["coverage"]:
                    status="noop"
                elif at==current["source_at"]:
                    status="version_conflict"

        # Retrieve actual old observations for matched products, not a hash-only comparison.
        ids=[r["product_id"] for k,r in old.items() if k in products]
        old_obs={}
        if ids:
            base="""FROM scope_product_state st JOIN operation_observations ob
                  ON ob.projection_id=st.last_projection_id AND ob.product_id=st.product_id
                  JOIN source_row_versions v ON v.id=ob.row_version_id
                  WHERE st.scope_id=%s AND st.product_id=ANY(%s)"""
            limits=conn.execute("SELECT count(*) n,coalesce(sum(octet_length(v.cells::text)),0) bytes "+base,(scope,ids)).fetchone()
            if limits["n"]>MAX_ROWS or limits["bytes"]>MAX_PAYLOAD*2:
                raise ImportConflict("comparison_budget")
            layouts={}
            for r in conn.execute("SELECT st.product_id,v.schema_id,v.sheet_no,v.cells "+base,(scope,ids)):
                sid=r["schema_id"]
                if sid not in layouts:
                    if len(layouts)>=16: raise ImportConflict("comparison_schema_limit")
                    layouts[sid]=conn.execute("SELECT layout FROM source_schemas WHERE id=%s",(sid,)).fetchone()["layout"]
                old_obs.setdefault(r["product_id"],[]).append(old_fields(layouts[sid],r["sheet_no"],r["cells"]))

        diff={"new":[],"changed":[],"unchanged":[],"returned":[],"missing":[]}
        changes={}
        details={}
        detail_bytes=0
        plans={}
        local_revisions={}
        for key,p in products.items():
            previous=old.get(key)
            if previous is None: diff["new"].append(key)
            else:
                before=old_obs.get(previous["product_id"],[])
                if previous["presence"]=="absent": diff["returned"].append(key)
                if grouped(before)!=grouped(p["observations"]):
                    diff["changed"].append(key)
                    changes[key]=changed_fields(before,p["observations"])
                    if not changes[key]: changes[key]=["Сочетание наблюдений"]
                    delta={}
                    for field in changes[key]:
                        b=[x.get(field) for x in before]
                        a=[x.get(field) for x in p["observations"]]
                        entry={"before":b,"after":a}
                        size=len(canonical(entry))
                        if field!="Сочетание наблюдений" and size<=16384 and detail_bytes+size<=512*1024:
                            delta[field]=entry;detail_bytes+=size
                    if delta: details[key]=delta
                elif previous["presence"]=="present": diff["unchanged"].append(key)
            local=global_ids.get(key)
            local_revisions[key]={"product":str(local["id"]) if local else None,"revision":local["local_revision"] if local else 0}
            proposal=p["plan"]
            plans[key]={"proposal":proposal,"initial":local is None,
                        "local_revision":local_revisions[key]["revision"],
                        "local_plan":None if local is None else {
                            "kind":local["plan_kind"],"date":local["plan_date"].isoformat() if local["plan_date"] else None,
                            "note":local["plan_note"]}}
        if coverage=="complete":
            diff["missing"]=[k for k,r in old.items() if k not in products and r["presence"]=="present"]
        before_count=sum(r["presence"]=="present" for r in old.values())
        shrink=coverage=="complete" and (not products or (before_count>0 and len(products)*2<=before_count))
        revision=current["revision"] if current else 0
        # The token binds exact uploaded bytes, normalized policy, confirmed source metadata,
        # scope revision and local revisions. Recomputed under the same write lock on apply.
        token=digest(canonical({"file":parsed.file_digest,"layout":parsed.schema,"rows":parsed.rows,
            "source":str(source),"scope":str(scope),"at":at.isoformat(),"version":version,"coverage":coverage,
            "filename":filename,"actor":actor,"rule":rule_for(active(conn,scope)),"revision":revision,"local":local_revisions}))
        order_keys={p["order"] for p in products.values()}
        existing_orders={r["external_key"] for r in conn.execute(
            "SELECT external_key FROM orders WHERE source_id=%s AND external_key=ANY(%s)",(source,list(order_keys)))}
        changed_orders={products[k]["order"] for k in diff["new"]+diff["changed"]+diff["returned"]}&existing_orders
        new_orders=order_keys-existing_orders
        order_counts={"new":len(new_orders),"changed":len(changed_orders),"unchanged":len(order_keys-new_orders-changed_orders)}
        summary={"order_counts":order_counts,"token":token,"revision":revision,"status":status,"errors":errors,"counts":{k:len(v) for k,v in diff.items()},
                 "rows":len(parsed.rows),"observations":len(normalized["mappings"]),
                 "products":len(products),"orders":len({p["order"] for p in products.values()}),
                 "potential_duplicate_rows":normalized["potential_duplicate_rows"],
                 "requires_shrink_confirmation":shrink,"plans":plans,"changes":changes,"details":details,"diff":diff}
        return summary,current,old,global_ids

    def preview(self,parsed,*,source,scope,source_at,coverage,filename,actor,source_version=None,auto=False):
        meta=metadata(source,scope,source_at,source_version,coverage,filename,actor,parsed)
        prepare(parsed.schema,parsed.rows)
        normalized=normalize(parsed,meta[2].astimezone(ZoneInfo("Europe/Samara")).date())
        with psycopg.connect(self.manager.dsn,connect_timeout=5,row_factory=dict_row,
             options="-c statement_timeout=15000") as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            return self._preview(conn,parsed,meta,normalized,auto=auto)[0]

    def apply(self,parsed,*,source,scope,source_at,coverage,filename,actor,attempt,token,
              source_version=None,allow_shrink=False,plan_choices=None,auto=False):
        meta=metadata(source,scope,source_at,source_version,coverage,filename,actor,parsed)
        source,scope,at,version,coverage,filename,actor=meta
        attempt=uuid(attempt);checksum(token)
        if type(allow_shrink) is not bool: raise ValueError("shrink confirmation")
        choices={} if plan_choices is None else plan_choices
        if type(choices) is not dict or len(choices)>MAX_ROWS: raise ValueError("plan choices")
        for key,value in choices.items():
            text(key,300,empty=False)
            if value!="skip": date.fromisoformat(text(value,10,empty=False))
        prepared=prepare(parsed.schema,parsed.rows)
        normalized=normalize(parsed,at.astimezone(ZoneInfo("Europe/Samara")).date())
        rule_version,mappings,mapped_bytes=self.projections._validate(RULE,normalized["mappings"])
        if prepared.payload_bytes+mapped_bytes>MAX_PAYLOAD:
            raise ImportConflict("combined_transaction_budget")
        request_digest=digest(canonical({"token":token,"file":parsed.file_digest,"source":str(source),"scope":str(scope),
             "at":at.isoformat(),"version":version,"coverage":coverage,"filename":filename,"actor":actor,
             "shrink":allow_shrink,"choices":choices}))
        # A conservative fixed upper bound includes scope state/event writes,
        # not just the raw cell payload. All cooperating DB/file writes excluded.
        with admitted(self.manager,MAX_PAYLOAD,MAX_ROWS) as (conn,check):
            receipt=conn.execute("SELECT * FROM import_receipts WHERE attempt_id=%s",(attempt,)).fetchone()
            if receipt:
                if receipt["request_digest"]!=request_digest: raise ImportConflict("attempt_conflict")
                return {k:receipt[k] for k in ("outcome","snapshot_id","projection_id","revision")}
            view,current,old,global_ids=self._preview(conn,parsed,meta,normalized,auto=auto)
            if view["token"]!=token: raise StalePreview("preview_changed")
            if view["errors"]: raise ImportConflict("critical_mapping_conflict")
            if view["status"] in ("older","version_conflict"): raise ImportConflict(view["status"])
            if view["requires_shrink_confirmation"] and not allow_shrink and view["status"]!="noop":
                raise ImportConflict("confirm_empty_or_shrunk")
            if view["status"]=="noop":
                result={"outcome":"noop","snapshot_id":current["snapshot_id"],"projection_id":current["projection_id"],"revision":current["revision"]}
            else:
                initial={}
                for key,info in view["plans"].items():
                    if auto or not info["initial"]: continue
                    proposal=info["proposal"]
                    kind=proposal["kind"]
                    if kind=="proposal":
                        choice=choices.get(key,"skip")
                        # Ambiguous dates stay in the immutable source rows for later planning.
                        if choice=="skip": continue
                        if choice not in proposal["candidates"]: raise ImportConflict("invalid_plan_choice")
                        initial[key]=("date",date.fromisoformat(choice),None)
                    elif kind=="date":
                        initial[key]=("date",date.fromisoformat(proposal["date"]),None)
                    elif kind=="note": initial[key]=("note",None,proposal["note"])
                if set(choices)-{k for k,v in view["plans"].items() if v["initial"] and v["proposal"]["kind"]=="proposal"}:
                    raise ImportConflict("unexpected_plan_choice")
                snap=self.snapshots._accept_prepared(conn,check,source=source,scope=scope,attempt=attempt,filename=filename,
                    file_digest=parsed.file_digest,actor=actor,coverage=coverage,parser_version="ooxml-1",mapping_version="1",
                    prepared=prepared,source_version=version,source_at=at)
                rule_version,mappings,_=self.projections._validate(rule_for(active(conn,scope)),normalized['mappings'])
                projection=self.projections._build(conn,check,snap,rule_version,mappings)
                observed=conn.execute("""SELECT p.id,p.external_key,pp.first_seen,pp.last_seen
                        FROM projection_presence pp JOIN products p ON p.id=pp.product_id
                        WHERE pp.projection_id=%s""",(projection,)).fetchall()
                def event(pid,kind,before,after):
                    conn.execute("""INSERT INTO change_events(id,product_id,projection_id,kind,before_value,after_value)
                         VALUES(%s,%s,%s,%s,%s,%s)""",(uuid4(),pid,projection,kind,Jsonb(before),Jsonb(after)))
                for i,row in enumerate(observed):
                    key=row["external_key"];pid=row["id"];previous=old.get(key)
                    conn.execute("""INSERT INTO scope_product_state(scope_id,source_id,product_id,last_projection_id,presence,first_seen,last_seen)
                        VALUES(%s,%s,%s,%s,'present',%s,%s)
                        ON CONFLICT(scope_id,product_id) DO UPDATE SET last_projection_id=excluded.last_projection_id,
                        presence='present',last_seen=excluded.last_seen""",
                        (scope,source,pid,projection,row["first_seen"],row["last_seen"]))
                    if previous is None: event(pid,"first_seen",None,{"presence":"present"})
                    else:
                        if previous["presence"]=="absent":
                            event(pid,"returned",{"presence":"absent"},{"presence":"present"})
                        if key in view["changes"]:
                            # Immutable projection references are the exact before/after
                            # values; no duplicate copies of all cell data in the audit.
                            fields=view["changes"][key]
                            event(pid,"observations_changed",
                                  {"projection":str(previous["last_projection_id"]),"fields":fields},
                                  {"projection":str(projection),"fields":fields})
                    if key in initial:
                        kind,d,note=initial[key]
                        state={"plan_kind":kind,"plan_date":d.isoformat() if d else None,"plan_note":note,
                               "priority":None,"manual_status":None,"assignment":None}
                        conn.execute("""INSERT INTO product_local_state(product_id,revision,plan_kind,plan_date,plan_note)
                            VALUES(%s,1,%s,%s,%s)""",(pid,kind,d,note))
                        conn.execute("INSERT INTO product_local_history(product_id,revision,actor,state) VALUES(%s,1,%s,%s)",
                                     (pid,actor,Jsonb(state)))
                    if i%64==0: check()
                for i,key in enumerate(view["diff"]["missing"]):
                    previous=old[key]
                    conn.execute("UPDATE scope_product_state SET presence='absent' WHERE scope_id=%s AND product_id=%s",
                                 (scope,previous["product_id"]))
                    event(previous["product_id"],"missing",{"presence":"present"},{"presence":"absent"})
                    if i%64==0: check()
                revision=view["revision"]+1
                conn.execute("""INSERT INTO scope_current(scope_id,source_id,revision,snapshot_id,projection_id,source_at,source_version,coverage)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(scope_id) DO UPDATE SET revision=excluded.revision,
                    snapshot_id=excluded.snapshot_id,projection_id=excluded.projection_id,source_at=excluded.source_at,
                    source_version=excluded.source_version,coverage=excluded.coverage""",(scope,source,revision,snap,projection,at,version,coverage))
                result={"outcome":"applied","snapshot_id":snap,"projection_id":projection,"revision":revision}
            conn.execute("""INSERT INTO import_receipts(attempt_id,scope_id,request_digest,outcome,snapshot_id,projection_id,revision)
                VALUES(%s,%s,%s,%s,%s,%s,%s)""",(attempt,scope,request_digest,result["outcome"],result["snapshot_id"],result["projection_id"],result["revision"]))
            if auto:
                summary={k:view[k] for k in ("rows","orders","products","observations","potential_duplicate_rows","counts","status","order_counts")}
                conn.execute("""UPDATE narjad_history SET state=%s,summary=%s,updated_at=now()
                    WHERE id=%s AND state='pending'""",(result["outcome"],Jsonb(summary),attempt))
            return result
