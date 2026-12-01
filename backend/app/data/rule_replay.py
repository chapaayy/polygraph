"""Read-only first phase of rule reprocessing.

Rebuild proposed mappings from immutable source facts, not from already
normalized rows. Includes old snapshots that still supply current/absent
positions after partial imports. Never alter identities or activate a rule
during preview. Only known implemented adapter versions are executable.
"""
from collections import Counter,defaultdict
from datetime import timedelta
from hashlib import sha256
from time import monotonic
from zoneinfo import ZoneInfo
from .production import ProductionStore
from .normalize import normalize,RULE
from .xlsx import ParsedWorkbook
from .codec import canonical,MAX_ROWS,MAX_PAYLOAD
from .snapshots import uuid
from .policy import VERSION
from .rule_settings import active,get_settings,rule_for,classify,DEFAULT
from .projection import ProjectionStore
from .write import admitted
from .local import RevisionConflict
from psycopg.types.json import Jsonb
from uuid import uuid4
from .codec import text

MAX_PROJECTIONS=32
MAX_PREVIEW_ROWS=MAX_ROWS
MAX_PREVIEW_BYTES=MAX_PAYLOAD*2
MAX_DETAILS=100
ADAPTER="1c-provisional-v1"

class ReplayLimit(ValueError):pass

def compare_mappings(old,proposed):
    """Pure coordinate identity comparison; absence in a partial snapshot is
    not a merge, split, or completion decision."""
    old_by={(r["sheet_no"],r["row_no"]):r for r in old}
    new_by={(r["sheet_no"],r["row_no"]):r for r in proposed}
    if len(old_by)!=len(old) or len(new_by)!=len(proposed):raise ValueError("duplicate coordinate")
    forward=defaultdict(set);back=defaultdict(set)
    counts=Counter(unchanged=0,labels_changed=0,identity_changed=0,added=0,removed=0,merge=0,split=0)
    details=[]
    def record(code,pos):
        counts[code]+=1
        if len(details)<MAX_DETAILS:details.append({"code":code,"sheet":pos[0],"row":pos[1]})
    for pos in sorted(old_by.keys()|new_by.keys()):
        a=old_by.get(pos);b=new_by.get(pos)
        if a is None:record("added",pos);continue
        if b is None:record("removed",pos);continue
        identity=(a["order_key"],a["product_key"]);target=(b["order_key"],b["product_key"])
        forward[identity].add(target);back[target].add(identity)
        if identity!=target or a.get("operation_key")!=b.get("operation_key"):record("identity_changed",pos)
        elif any(a.get(k)!=b.get(k) for k in ("operation_label","source_status","next_operation")):record("labels_changed",pos)
        else:counts["unchanged"]+=1
    counts["merge"]=sum(len(v)>1 for v in back.values())
    counts["split"]=sum(len(v)>1 for v in forward.values())
    return dict(counts),details

class RuleReplay:
    def __init__(self,manager):self.manager=manager;self.production=ProductionStore(manager)
    def inventory(self,scope):
        scope=uuid(scope)
        with self.production.read() as conn:
            current=conn.execute("""SELECT c.revision,c.snapshot_id,c.projection_id,c.source_at,
                    r.id rule_id,r.name,r.normalization_version,r.matching_version,r.status_version
                FROM scope_current c JOIN projection_versions p ON p.id=c.projection_id
                JOIN rule_versions r ON r.id=p.rule_version_id WHERE c.scope_id=%s""",(scope,)).fetchone()
            versions=conn.execute("""SELECT r.id,r.name,r.normalization_version,r.matching_version,r.status_version,
                       count(p.id) projections,max(p.created_at) latest
                FROM projection_versions p JOIN rule_versions r ON r.id=p.rule_version_id
                WHERE p.scope_id=%s AND p.sealed GROUP BY r.id ORDER BY latest DESC LIMIT 100""",(scope,)).fetchall()
            saved=conn.execute("SELECT id,name,config,actor,created_at FROM rule_settings WHERE scope_id=%s ORDER BY created_at DESC",(scope,)).fetchall()
            history=conn.execute("SELECT id,before_id,after_id,actor,created_at,revision,snapshot_id FROM rule_activations WHERE scope_id=%s ORDER BY revision DESC LIMIT 100",(scope,)).fetchall()
            return {"scope":scope,"current":current,"versions":versions,"saved":saved,"active_settings":active(conn,scope),"history":history,"default":DEFAULT,
                    "available_adapters":[{"id":ADAPTER,"rule":RULE,"status_policy":VERSION}]}
    def preview(self,scope,adapter,settings_id=None):
        scope=uuid(scope)
        if adapter!=ADAPTER:raise ValueError("unsupported adapter version")
        with self.manager.paths.open() as root,self.manager.transaction() as conn:self.manager._capacity(conn,root)
        with self.production.read() as conn:
            return self._preview(conn,scope,adapter,settings_id)[0]

    def _preview(self,conn,scope,adapter,settings_id):
            deadline=monotonic()+25
            before_id=active(conn,scope)
            before=get_settings(conn,scope,before_id)
            target=get_settings(conn,scope,settings_id)
            current=conn.execute("SELECT * FROM scope_current WHERE scope_id=%s",(scope,)).fetchone()
            if not current:raise KeyError("no accepted snapshot")
            refs=conn.execute("""SELECT DISTINCT last_projection_id id FROM scope_product_state WHERE scope_id=%s
               UNION SELECT projection_id FROM scope_current WHERE scope_id=%s LIMIT 33""",(scope,scope)).fetchall()
            if len(refs)>MAX_PROJECTIONS:raise ReplayLimit("too_many_active_snapshots")
            states=conn.execute("""SELECT st.product_id,st.last_projection_id,st.presence,l.manual_status,l.actual_date,coalesce(l.revision,0) local_revision
                FROM scope_product_state st LEFT JOIN product_local_state l ON l.product_id=st.product_id
                WHERE st.scope_id=%s ORDER BY st.product_id LIMIT 10001""",(scope,)).fetchall()
            if len(states)>MAX_PREVIEW_ROWS:raise ReplayLimit("scope_size_limit")
            reports=[];builds=[];totals=Counter();errors=[];payload=0;nrows=0;mapping_bytes=0
            for ref in sorted(str(r["id"]) for r in refs):
                if monotonic()>deadline:raise ReplayLimit("replay_deadline")
                h=conn.execute("""SELECT p.id,p.snapshot_id,p.composition_id,s.schema_id,ss.layout,i.source_at,i.file_digest,
                       c.row_count
                    FROM projection_versions p JOIN source_snapshots s ON s.id=p.snapshot_id
                    JOIN snapshot_compositions c ON c.id=p.composition_id JOIN source_schemas ss ON ss.id=s.schema_id
                    JOIN imports i ON i.id=s.import_id WHERE p.id=%s AND p.scope_id=%s AND p.sealed""",(ref,scope)).fetchone()
                if not h:raise ValueError("unsealed or missing projection")
                nrows+=h["row_count"]
                if nrows>MAX_PREVIEW_ROWS:raise ReplayLimit("replay_row_limit")
                if h["source_at"] is None:raise ValueError("source timestamp required for replay")
                raw=conn.execute("""SELECT m.sheet_no,m.row_no,v.cells FROM snapshot_membership m
                     JOIN source_row_versions v ON v.id=m.row_version_id WHERE m.composition_id=%s
                     ORDER BY m.sheet_no,m.row_no""",(h["composition_id"],)).fetchall()
                if len(raw)!=h["row_count"]:raise ValueError("snapshot membership mismatch")
                payload+=len(canonical(h["layout"]))+sum(len(canonical(r["cells"])) for r in raw)
                if payload>MAX_PREVIEW_BYTES:raise ReplayLimit("replay_payload_limit")
                parsed=ParsedWorkbook(h["file_digest"],h["layout"],tuple((r["sheet_no"],r["row_no"],r["cells"]) for r in raw))
                normal=normalize(parsed,h["source_at"].astimezone(ZoneInfo("Europe/Samara")).date())
                old=conn.execute("""SELECT ob.sheet_no,ob.row_no,o.external_key order_key,p.external_key product_key,
                    op.external_key operation_key,ob.operation_label,ob.source_status,ob.next_operation
                    FROM operation_observations ob JOIN products p ON p.id=ob.product_id JOIN orders o ON o.id=p.order_id
                    LEFT JOIN operations op ON op.id=ob.operation_id WHERE ob.projection_id=%s""",(ref,)).fetchall()
                counts,details=compare_mappings(old,normal["mappings"])
                totals.update(counts)
                errors.extend({"projection":ref,**e} for e in normal["errors"][:max(0,MAX_DETAILS-len(errors))])
                mapping_bytes+=len(canonical(normal["mappings"]))
                if mapping_bytes>MAX_PAYLOAD:raise ReplayLimit("replay_mapping_limit")
                builds.append((ref,h["snapshot_id"],normal["mappings"]))
                reports.append({"projection":ref,"snapshot":str(h["snapshot_id"]),"counts":counts,
                                "details":details,"mapping_digest":sha256(canonical(normal["mappings"])).hexdigest()})
            state_token=[{**r,"product_id":str(r["product_id"]),"last_projection_id":str(r["last_projection_id"])} for r in states]
            effects=Counter()
            for row in states:
                a=b="completed" if row["actual_date"] is not None else None
                if a is None:a=classify(row["manual_status"],before);b=classify(row["manual_status"],target)
                if a!=b:effects[a+" → "+b]+=1
            new_events=conn.execute("""SELECT e.product_id,ep.snapshot_id,
                    (ei.source_at AT TIME ZONE 'Europe/Samara')::date AS source_day
                    FROM change_events e JOIN projection_versions ep ON ep.id=e.projection_id
                    JOIN source_snapshots es ON es.id=ep.snapshot_id JOIN imports ei ON ei.id=es.import_id
                    WHERE ep.scope_id=%s AND e.kind='first_seen' LIMIT 10001""",(scope,)).fetchall()
            if len(new_events)>MAX_PREVIEW_ROWS:raise ReplayLimit("newness_history_limit")
            anchor=current["source_at"].astimezone(ZoneInfo("Europe/Samara")).date()
            def new_ids(config):
                days=config["new_days"]
                return {e["product_id"] for e in new_events if
                    (e["snapshot_id"]==current["snapshot_id"] if days==0 else
                     e["source_day"] is not None and anchor-timedelta(days=days-1)<=e["source_day"]<=anchor)}
            was,will=new_ids(before),new_ids(target)
            newness={"before":len(was),"after":len(will),"added":len(will-was),"removed":len(was-will)}
            token=sha256(canonical({"before":str(before_id),"target":str(settings_id),"config":target,"scope":str(scope),"revision":current["revision"],"snapshot":str(current["snapshot_id"]),
                 "adapter":adapter,"rule":rule_for(settings_id),"reports":reports,"states":state_token})).hexdigest()
            blocked=bool(errors or any(totals[k] for k in ("identity_changed","added","removed","merge","split")))
            return {"scope":str(scope),"revision":current["revision"],"snapshot":str(current["snapshot_id"]),
                    "adapter":adapter,"token":token,"counts":dict(totals),"errors":errors,"projections":reports,
                    "blocked":blocked,"local_positions":len(states),"read_only":True,"settings_id":str(settings_id) if settings_id else None,
                    "active_settings":str(before_id) if before_id else None,"status_changes":dict(effects),"newness":newness,"before":before,"after":target},builds,current


    def apply(self,scope,adapter,settings_id,token,actor):
        scope=uuid(scope);settings_id=uuid(settings_id) if settings_id else None
        text(actor,200,empty=False)
        if adapter!=ADAPTER:raise ValueError("unsupported adapter")
        # Full upper bound includes coexistence, indexes and WAL; same lock as
        # imports/plans, no writes before successful re-preview and guard.
        with admitted(self.manager,MAX_PAYLOAD,MAX_ROWS) as (conn,check):
            view,builds,current=self._preview(conn,scope,adapter,settings_id)
            if view["token"]!=token:raise RevisionConflict("rules_preview_changed")
            if view["blocked"]:raise RevisionConflict("rules_identity_conflict")
            previous=active(conn,scope)
            if previous==settings_id:return {"revision":current["revision"],"unchanged":True}
            if conn.execute("SELECT count(*) n FROM rule_activations WHERE scope_id=%s",(scope,)).fetchone()["n"]>=1024:
                raise ReplayLimit("rule_history_limit")
            projections=ProjectionStore(self.manager)
            mapping={}
            for ref,snapshot,rows in builds:
                version,normalized,payload=projections._validate(rule_for(settings_id),rows)
                existing=conn.execute("""SELECT p.id FROM projection_versions p JOIN rule_versions r ON r.id=p.rule_version_id
                    WHERE p.snapshot_id=%s AND p.sealed AND r.name=%s AND r.normalization_version=%s
                      AND r.matching_version=%s AND r.status_version=%s ORDER BY p.created_at,p.id LIMIT 1""",(snapshot,*version)).fetchone()
                new=existing["id"] if existing else projections._build(conn,check,snapshot,version,normalized)
                # Reuse only an exact identity/coordinate/label match. No silent
                # mutation of history or loss of local UUIDs.
                mismatch=conn.execute("""SELECT 1 FROM (
                    (SELECT sheet_no,row_no,row_version_id,product_id,operation_id,operation_label,source_status,next_operation
                       FROM operation_observations WHERE projection_id=%s
                     EXCEPT SELECT sheet_no,row_no,row_version_id,product_id,operation_id,operation_label,source_status,next_operation
                       FROM operation_observations WHERE projection_id=%s)
                    UNION ALL
                    (SELECT sheet_no,row_no,row_version_id,product_id,operation_id,operation_label,source_status,next_operation
                       FROM operation_observations WHERE projection_id=%s
                     EXCEPT SELECT sheet_no,row_no,row_version_id,product_id,operation_id,operation_label,source_status,next_operation
                       FROM operation_observations WHERE projection_id=%s)) d LIMIT 1""",(ref,new,new,ref)).fetchone()
                if mismatch:raise RevisionConflict("rules_projection_mismatch")
                mapping[ref]=str(new)
                conn.execute("UPDATE scope_product_state SET last_projection_id=%s WHERE scope_id=%s AND last_projection_id=%s",(new,scope,ref))
                check()
            revision=current["revision"]+1
            conn.execute("UPDATE scope_current SET revision=%s,projection_id=%s WHERE scope_id=%s",
                         (revision,mapping[str(current["projection_id"])],scope))
            conn.execute("""INSERT INTO scope_rule_current(scope_id,settings_id) VALUES(%s,%s)
               ON CONFLICT(scope_id) DO UPDATE SET settings_id=excluded.settings_id""",(scope,settings_id))
            conn.execute("""INSERT INTO rule_activations(id,scope_id,before_id,after_id,actor,revision,snapshot_id,projection_map)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",(uuid4(),scope,previous,settings_id,actor,revision,current["snapshot_id"],Jsonb(mapping)))
            return {"revision":revision,"unchanged":False,"projections":mapping}
