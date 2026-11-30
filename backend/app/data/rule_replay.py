"""Read-only first phase of rule reprocessing.

Rebuild proposed mappings from immutable source facts, not from already
normalized rows. Includes old snapshots that still supply current/absent
positions after partial imports. Never alter identities or activate a rule
during preview. Only known implemented adapter versions are executable.
"""
from collections import Counter,defaultdict
from hashlib import sha256
from time import monotonic
from zoneinfo import ZoneInfo
from .production import ProductionStore
from .normalize import normalize,RULE
from .xlsx import ParsedWorkbook
from .codec import canonical,MAX_ROWS,MAX_PAYLOAD
from .snapshots import uuid
from .policy import VERSION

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
            return {"scope":scope,"current":current,"versions":versions,
                    "available_adapters":[{"id":ADAPTER,"rule":RULE,"status_policy":VERSION}]}
    def preview(self,scope,adapter):
        scope=uuid(scope)
        if adapter!=ADAPTER:raise ValueError("unsupported adapter version")
        deadline=monotonic()+25
        with self.manager.paths.open() as root,self.manager.transaction() as conn:self.manager._capacity(conn,root)
        with self.production.read() as conn:
            current=conn.execute("SELECT * FROM scope_current WHERE scope_id=%s",(scope,)).fetchone()
            if not current:raise KeyError("no accepted snapshot")
            refs=conn.execute("""SELECT DISTINCT last_projection_id id FROM scope_product_state WHERE scope_id=%s
               UNION SELECT projection_id FROM scope_current WHERE scope_id=%s LIMIT 33""",(scope,scope)).fetchall()
            if len(refs)>MAX_PROJECTIONS:raise ReplayLimit("too_many_active_snapshots")
            states=conn.execute("""SELECT st.product_id,st.last_projection_id,st.presence,coalesce(l.revision,0) local_revision
                FROM scope_product_state st LEFT JOIN product_local_state l ON l.product_id=st.product_id
                WHERE st.scope_id=%s ORDER BY st.product_id LIMIT 10001""",(scope,)).fetchall()
            if len(states)>MAX_PREVIEW_ROWS:raise ReplayLimit("scope_size_limit")
            reports=[];totals=Counter();errors=[];payload=0;nrows=0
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
                reports.append({"projection":ref,"snapshot":str(h["snapshot_id"]),"counts":counts,
                                "details":details,"mapping_digest":sha256(canonical(normal["mappings"])).hexdigest()})
            state_token=[{**r,"product_id":str(r["product_id"]),"last_projection_id":str(r["last_projection_id"])} for r in states]
            token=sha256(canonical({"scope":str(scope),"revision":current["revision"],"snapshot":str(current["snapshot_id"]),
                 "adapter":adapter,"rule":RULE,"reports":reports,"states":state_token})).hexdigest()
            blocked=bool(errors or any(totals[k] for k in ("identity_changed","added","removed","merge","split")))
            return {"scope":str(scope),"revision":current["revision"],"snapshot":str(current["snapshot_id"]),
                    "adapter":adapter,"token":token,"counts":dict(totals),"errors":errors,"projections":reports,
                    "blocked":blocked,"local_positions":len(states),"read_only":True}
