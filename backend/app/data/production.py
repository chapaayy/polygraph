"""Shared bounded production read query (UI; future export uses the same policy).

One row per product within a source scope. Source fields are observations, not
summed quantities. Missing is presence only. No completion inference.
"""
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from contextlib import contextmanager,nullcontext
from datetime import date
from .policy import CATEGORIES,category_sql,completion_expr
from .sections import operations_for,config as sections_config
import psycopg
from psycopg.rows import dict_row
from .snapshots import uuid
from .codec import text
from .xlsx import HEADERS,heading

SOURCE_FIELDS={
    "client":"Контрагент","manager":"Менеджер","template":"ШаблонПродукции","brand":"Бренд",
    "quantity":"Тираж","length":"Длина","width":"Ширина","source_date":"Дата",
    "deadline":"Дата исполнения","deadline_time":"Время исполнения","production_since":"В производстве с",
    "operation":"Операция","operation_status":"Статус операции","next_operation":"Следующая операция",
    "taken_by":"Взял в работу",
}
BASE_FIELDS={"number":"Номер","order":"Заявка","plan":"Предварительный срок","agreed_date":"Согласованный срок","actual_date":"Фактическое выполнение","raw_plan":"План из Excel","completion":"Выполнение","presence":"Присутствие",
             "priority":"Приоритет","first_seen":"Впервые замечено","last_seen":"Последнее наблюдение"}
COLUMNS=[("plan",BASE_FIELDS["plan"]),("agreed_date",BASE_FIELDS["agreed_date"]),("actual_date",BASE_FIELDS["actual_date"]),("raw_plan",BASE_FIELDS["raw_plan"]),("completion",BASE_FIELDS["completion"]),("number",BASE_FIELDS["number"]),
         *[(k,v) for k,v in SOURCE_FIELDS.items()],("order",BASE_FIELDS["order"]),
         *[(k,BASE_FIELDS[k]) for k in ("presence","priority","first_seen","last_seen")]]
SORT_BASE={"number":"p.external_key","order":"o.external_key","plan":"l.plan_date","agreed_date":"l.agreed_date","actual_date":"l.actual_date","completion":completion_expr(),
           "presence":"st.presence","priority":"l.priority","first_seen":"st.first_seen","last_seen":"st.last_seen"}
GROUPS=("none","order","plan","deadline","manager","operation","presence")
NUMERIC=("quantity","length","width")
DATE_FIELDS=("source_date","deadline","production_since")
MAX_PAGE=50
SAMPLE=3

def pattern(s):
    text(s,200)
    return "%"+s.replace("\\","\\\\").replace("%","\\%").replace("_","\\_")+"%"

def value_expr(key):
    # Only compile server-owned constants into SQL.
    field=SOURCE_FIELDS[key].replace("'","''")
    return f"production_cell(ss.layout,v.sheet_no,v.cells,'{field}')"

def observations(expr,condition=""):
    return f"""SELECT {expr} FROM operation_observations ob
        JOIN source_row_versions v ON v.id=ob.row_version_id
        JOIN source_schemas ss ON ss.id=v.schema_id
        WHERE ob.product_id=st.product_id AND ob.projection_id=st.last_projection_id {condition}"""

def sort_expr(key,section_filter=""):
    if key in SORT_BASE:return SORT_BASE[key]
    if key=="raw_plan":return "("+observations("min(production_value(v.cells->0))",section_filter)+")"
    cell=value_expr(key)
    val=f"production_value({cell})"
    if key in NUMERIC:
        # Only bounded ordinary decimal representations are cast; unusual
        # numbers remain visible in raw data but sort as unknown.
        val=f"CASE WHEN {val} ~ '^[+-]?[0-9]{{1,15}}([.][0-9]{{1,8}})?$' THEN ({val})::numeric END"
    elif key in DATE_FIELDS:val=f"production_date({cell})"
    return "("+observations(f"min({val})",section_filter)+")"

def group_expr(key,section_filter=""):
    if key=="none":return "NULL::text"
    if key in SORT_BASE:return f"({SORT_BASE[key]})::text"
    val=f"production_date({value_expr(key)})" if key=="deadline" else f"production_value({value_expr(key)})"
    return "("+observations(f"CASE WHEN count(DISTINCT {val})>1 THEN 'Несколько значений' ELSE min({val}) END",section_filter)+")"

class ProductionStore:
    def __init__(self,manager):self.manager=manager

    @contextmanager
    def read(self):
        with psycopg.connect(self.manager.dsn,connect_timeout=5,row_factory=dict_row,
             options="-c statement_timeout=15000 -c idle_in_transaction_session_timeout=30000") as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            yield conn

    def scopes(self):
        with self.read() as conn:
            return conn.execute("""SELECT sc.id AS scope_id,s.id AS source_id,s.name,sc.scope_key,
                 c.revision,c.source_at,c.coverage FROM source_scopes sc JOIN sources s ON s.id=sc.source_id
                 LEFT JOIN scope_current c ON c.scope_id=sc.id ORDER BY s.name,sc.scope_key LIMIT 500""").fetchall()

    def query(self,scope,*,search="",presence="present",plan="all",deadline="all",manager="",client="",
              operation="",status="",sort="plan",direction="asc",group="none",limit=30,offset=0,
              categories=(),category="all",selected=None,new_from=None,new_to=None,plan_from=None,plan_to=None,deadline_from=None,deadline_to=None,
              connection=None,samples=True,reference_date=None,section="",order="",cards=False,card_state="all",card_due="all"):
        scope=uuid(scope)
        if card_state not in ("all","completed","overdue","working","planned","waiting","unknown","incomplete") or card_due not in ("all","today","tomorrow","overdue","none"):
            raise ValueError("invalid card filters")
        if presence not in ("all","present","absent") or plan not in ("all","today","tomorrow","overdue","none","note","unplanned","planned","agreed","actual") or deadline not in ("all","today","tomorrow","overdue","none"):
            raise ValueError("invalid filters")
        if sort not in dict(COLUMNS) or direction not in ("asc","desc") or group not in GROUPS:raise ValueError("invalid sort/group")
        if type(limit) is not int or not 1<=limit<=MAX_PAGE or type(offset) is not int or not 0<=offset<=100000:
            raise ValueError("invalid page")
        today=reference_date if reference_date is not None else datetime.now(ZoneInfo("Europe/Samara")).date()
        if type(today) is not date:raise ValueError("reference date")
        args={"scope":scope,"today":today.isoformat(),"tomorrow":(today+timedelta(days=1)).isoformat(),
              "limit":limit,"offset":offset}
        clauses=["st.scope_id=%(scope)s"]
        section=section or "";order=order or ""
        text(section,64);text(order,300)
        section_filter=" AND ob.operation_label=ANY(%(section_ops)s::text[])" if section else ""
        def obs(expr,condition=""):return observations(expr,condition+section_filter)
        if section:clauses.append("EXISTS ("+obs("1")+")")
        if order:clauses.append("o.external_key=%(order)s");args["order"]=order
        if presence!="all":clauses.append("st.presence=%(presence)s");args["presence"]=presence
        if search:
            args["search"]=pattern(search)
            parts=["p.external_key ILIKE %(search)s","o.external_key ILIKE %(search)s"]
            for key in ("client","manager","template"):
                parts.append("EXISTS ("+obs("1",f"AND production_value({value_expr(key)}) ILIKE %(search)s")+")")
            clauses.append("("+" OR ".join(parts)+")")
        for key,value in (("manager",manager),("client",client),("operation",operation),("operation_status",status)):
            if value:
                args[key]=pattern(value)
                clauses.append("EXISTS ("+obs("1",f"AND production_value({value_expr(key)}) ILIKE %({key})s")+")")
        if plan=="unplanned":clauses.append("l.agreed_date IS NULL AND l.plan_date IS NULL AND l.actual_date IS NULL")
        elif plan=="planned":clauses.append("(l.plan_date IS NOT NULL OR l.agreed_date IS NOT NULL)")
        elif plan=="agreed":clauses.append("l.agreed_date IS NOT NULL")
        elif plan=="actual":clauses.append("l.actual_date IS NOT NULL")
        elif plan=="none":clauses.append("coalesce(l.plan_kind,'unset') IN ('unset','cleared')")
        elif plan=="note":clauses.append("l.plan_kind='note'")
        elif plan in ("today","tomorrow","overdue"):
            op="<" if plan=="overdue" else "="
            key="today" if plan=="overdue" else plan
            clauses.append(f"coalesce(l.agreed_date,l.plan_date) {op} %({key})s::date")
        if deadline!="all":
            val=f"production_date({value_expr('deadline')})"
            if deadline=="none":clauses.append("NOT EXISTS ("+obs("1",f"AND {val} IS NOT NULL")+")")
            else:
                op="<" if deadline=="overdue" else "="
                key="today" if deadline=="overdue" else deadline
                clauses.append("EXISTS ("+obs("1",f"AND {val} {op} %({key})s::text")+")")
        if selected is not None:
            if type(selected) is not list or len(selected)>1000:raise ValueError("selected limit")
            args["selected"]=[uuid(x) for x in selected]
            clauses.append("st.product_id=ANY(%(selected)s::uuid[])")
        if type(categories) not in (list,tuple) or len(categories)>len(CATEGORIES) or any(x not in CATEGORIES for x in categories):
            raise ValueError("category")
        for a,b in (("new_from","new_to"),("plan_from","plan_to"),("deadline_from","deadline_to")):
            values={"new_from":new_from,"new_to":new_to,"plan_from":plan_from,"plan_to":plan_to,"deadline_from":deadline_from,"deadline_to":deadline_to}
            for k in (a,b):
                value=values[k]
                if value is not None:date.fromisoformat(value)
                args[k]=value
            if values[a] and values[b] and values[a]>values[b]:raise ValueError("date range")
        for key,op in (("plan_from",">="),("plan_to","<=")):
            if args[key]:clauses.append(f"l.plan_kind='date' AND l.plan_date {op} %({key})s::date")
        conditions=[f"production_date({value_expr('deadline')}) {op} %({key})s::text" for key,op in
                    (("deadline_from",">="),("deadline_to","<=")) if args[key]]
        if conditions:clauses.append("EXISTS ("+obs("1","AND "+" AND ".join(conditions))+")")
        if category!='all':
            if category not in CATEGORIES:raise ValueError('category')
            extra='EXISTS ('+obs('1',f"AND production_date({value_expr('deadline')}) < %(today)s::text")+')'
            clauses.append(category_sql(category,extra))
        if categories:
            overdue="EXISTS ("+obs("1",f"AND production_date({value_expr('deadline')}) < %(today)s::text")+")"
            clauses.append("("+" OR ".join("("+category_sql(k,overdue)+")" for k in categories)+")")
        base="""FROM scope_product_state st JOIN products p ON p.id=st.product_id
            JOIN orders o ON o.id=p.order_id LEFT JOIN product_local_state l ON l.product_id=p.id
            JOIN projection_versions pv ON pv.id=st.last_projection_id
            JOIN source_snapshots snap ON snap.id=pv.snapshot_id JOIN imports imp ON imp.id=snap.import_id
            LEFT JOIN scope_rule_current rc ON rc.scope_id=st.scope_id LEFT JOIN rule_settings rs ON rs.id=rc.settings_id
            WHERE """+" AND ".join("("+c+")" for c in clauses)
        with (self.read() if connection is None else nullcontext(connection)) as conn:
            section_ops=operations_for(conn,section)
            if section:args["section_ops"]=section_ops
            current=conn.execute("SELECT c.revision,c.source_at,c.coverage,rc.settings_id::text AS settings_id FROM scope_current c LEFT JOIN scope_rule_current rc ON rc.scope_id=c.scope_id WHERE c.scope_id=%s",(scope,)).fetchone()
            if not conn.execute("SELECT 1 FROM source_scopes WHERE id=%s",(scope,)).fetchone():raise KeyError("scope_not_found")
            if section and current:current["section_revision"]=sections_config(conn)["revision"]
            if cards or card_state!="all" or card_due!="all":
                # Match through the same shared filters, then aggregate the
                # entire order, independent of product pagination or section.
                matched="SELECT DISTINCT o.id "+base
                full="""FROM scope_product_state st JOIN products p ON p.id=st.product_id
                    JOIN orders o ON o.id=p.order_id LEFT JOIN product_local_state l ON l.product_id=p.id
                    LEFT JOIN scope_rule_current rc ON rc.scope_id=st.scope_id
                    LEFT JOIN rule_settings rs ON rs.id=rc.settings_id
                    WHERE st.scope_id=%(scope)s AND o.id IN (SELECT id FROM matched)"""
                source_due="("+observations("min(production_date("+value_expr("deadline")+"))")+")"
                due=f"coalesce(l.agreed_date,l.plan_date,({source_due})::date)"
                client_name="("+observations("min(left(production_value("+value_expr("client")+"),256))")+")"
                template_name="("+observations("min(left(production_value("+value_expr("template")+"),256))")+")"
                working="EXISTS ("+observations("1","AND ob.source_status='В работе'")+")"
                waiting="EXISTS ("+observations("1","AND ob.source_status='В работу'")+")"
                order_sql=f"""WITH matched AS ({matched}), facts AS (
                    SELECT o.id AS order_id,o.external_key AS order_key,
                    {completion_expr()} AS completion,{due} AS due,
                    coalesce(l.agreed_date,l.plan_date) IS NOT NULL AS planned,
                    {client_name} AS client,{template_name} AS template,
                    {working} AS working,{waiting} AS waiting
                    {full}
                  ), grouped AS (
                    SELECT order_id,order_key,count(*) AS products,
                      count(*) FILTER(WHERE completion='completed') AS completed,
                      count(*) FILTER(WHERE completion='unknown') AS unknown,
                      min(due) FILTER(WHERE completion<>'completed') AS open_due,
                      min(due) AS earliest_due,min(client) AS client,min(template) AS template,
                      bool_or(completion<>'completed' AND due<%(today)s::date) AS overdue,
                      bool_or(completion<>'completed' AND working) AS working,
                      bool_or(completion<>'completed' AND waiting) AS waiting,
                      bool_or(completion<>'completed' AND planned) AS planned
                    FROM facts GROUP BY order_id,order_key
                  )
                  SELECT *,CASE WHEN completed=products THEN earliest_due ELSE open_due END AS due,
                    CASE WHEN completed=products THEN 'completed' WHEN overdue THEN 'overdue'
                         WHEN working THEN 'working' WHEN planned THEN 'planned' WHEN waiting THEN 'waiting'
                         WHEN unknown>0 THEN 'unknown' ELSE 'incomplete' END AS state FROM grouped"""
                predicates=[]
                if card_state!="all":
                    args["card_state"]=card_state
                    predicates.append("state=%(card_state)s")
                if card_due=="none":predicates.append("due IS NULL")
                elif card_due!="all":
                    op="<" if card_due=="overdue" else "="
                    key="today" if card_due=="overdue" else card_due
                    predicates.append(f"due {op} %({key})s::date")
                filtered="SELECT * FROM ("+order_sql+") order_facts"+(" WHERE "+" AND ".join(predicates) if predicates else "")
                if cards:
                    total=conn.execute("SELECT count(*) n FROM ("+filtered+") m",args).fetchone()["n"]
                    rows=conn.execute(filtered+""" ORDER BY overdue DESC NULLS LAST,due NULLS LAST,order_key,order_id
                        LIMIT %(limit)s OFFSET %(offset)s""",args).fetchall()
                    return {"scope":scope,"current":current,"total":total,"offset":offset,"limit":limit,
                            "orders":rows,"rows":[],"columns":[{"key":k,"label":v} for k,v in COLUMNS]}
                base+=" AND o.id IN (SELECT order_id FROM ("+filtered+") selected_orders)"
            total=conn.execute("SELECT count(*) n "+base,args).fetchone()["n"]
            rows=conn.execute(f"""SELECT st.product_id,st.last_projection_id,st.presence,st.first_seen,st.last_seen,
              p.external_key AS number,o.external_key AS order_key,coalesce(l.revision,0) local_revision,
              coalesce(l.plan_kind,'unset') plan_kind,l.plan_date,l.plan_note,l.agreed_date,l.actual_date,l.priority,l.manual_status,l.assignment,
              imp.source_at AS observed_source_at,imp.coverage AS observed_coverage,
              {completion_expr()} AS completion,
              ({category_sql('new','FALSE')}) AS is_new,
              (coalesce(l.agreed_date,l.plan_date) < %(today)s::date OR EXISTS ({obs('1',f'AND production_date({value_expr("deadline")}) < %(today)s::text')})) AS overdue,
              {group_expr(group,section_filter)} AS group_key
              {base} ORDER BY group_key NULLS LAST,{sort_expr(sort,section_filter)} {direction.upper()} NULLS LAST,st.product_id
              LIMIT %(limit)s OFFSET %(offset)s""",args).fetchall()
            byid={r["product_id"]:r for r in rows}
            for row in rows:row["fields"]={};row["operation_count"]=0;row["sample_count"]=0
            if rows and samples:
                # Samples for compact table only. Full exact observations have
                # a separate paginated detail endpoint. Filters/sort use all.
                sampled=conn.execute("""WITH ranked AS (
                    SELECT ob.*,count(*) OVER(PARTITION BY ob.product_id) AS n,
                      row_number() OVER(PARTITION BY ob.product_id ORDER BY ob.sheet_no,ob.row_no) AS rank
                    FROM scope_product_state st JOIN operation_observations ob
                    ON ob.projection_id=st.last_projection_id AND ob.product_id=st.product_id
                    WHERE st.scope_id=%s AND st.product_id=ANY(%s) AND (%s::text[] IS NULL OR ob.operation_label=ANY(%s::text[])))
                    SELECT r.product_id,r.n,r.rank,left(production_value(v.cells->0),256) AS raw_plan,
                       (SELECT jsonb_object_agg(c.value->'header'->>'value',
                          CASE WHEN length(production_value(v.cells->(c.idx::integer-1)))>256
                            THEN left(production_value(v.cells->(c.idx::integer-1)),256)||'…'
                            ELSE production_value(v.cells->(c.idx::integer-1)) END)
                         FROM jsonb_array_elements(ss.layout->'sheets'->(v.sheet_no-1)->'columns') WITH ORDINALITY c(value,idx)
                         WHERE btrim(c.value->'header'->>'value',E' \\t\\r\\n')=ANY(%s)
                           AND c.value->'header'->>'kind'='text') AS fields
                    FROM ranked r JOIN source_row_versions v ON v.id=r.row_version_id
                    JOIN source_schemas ss ON ss.id=v.schema_id WHERE r.rank<=%s
                    ORDER BY r.product_id,r.rank""",(scope,list(byid),section_ops,section_ops,list(SOURCE_FIELDS.values()),SAMPLE)).fetchall()
                reverse={v:k for k,v in SOURCE_FIELDS.items()}
                for s in sampled:
                    row=byid[s["product_id"]];row["operation_count"]=s["n"];row["sample_count"]+=1
                    if s["raw_plan"] is not None and s["raw_plan"] not in row["fields"].setdefault("raw_plan",[]):row["fields"]["raw_plan"].append(s["raw_plan"][:256])
                    for name,v in (s["fields"] or {}).items():
                        key=reverse.get(name.strip())
                        if key and v is not None and v not in row["fields"].setdefault(key,[]):row["fields"][key].append(v)
            return {"scope":scope,"current":current,"total":total,"offset":offset,"limit":limit,"rows":rows,
                    "columns":[{"key":k,"label":v} for k,v in COLUMNS]}

    def observations(self,scope,product,projection=None,offset=0,limit=5,connection=None,section=''):
        scope,product=uuid(scope),uuid(product)
        if type(limit) is not int or not 1<=limit<=10 or type(offset) is not int or not 0<=offset<=10000:raise ValueError("page")
        with (self.read() if connection is None else nullcontext(connection)) as conn:
            if projection is None:
                found=conn.execute("SELECT last_projection_id FROM scope_product_state WHERE scope_id=%s AND product_id=%s",(scope,product)).fetchone()
                if not found:raise KeyError("product_not_found")
                projection=found["last_projection_id"]
            else:projection=uuid(projection)
            if not conn.execute("SELECT 1 FROM projection_versions WHERE id=%s AND scope_id=%s AND sealed",(projection,scope)).fetchone():raise KeyError("projection_not_found")
            ops=operations_for(conn,section)
            total=conn.execute("SELECT count(*) n FROM operation_observations WHERE projection_id=%s AND product_id=%s AND (%s::text[] IS NULL OR operation_label=ANY(%s::text[]))",(projection,product,ops,ops)).fetchone()["n"]
            rows=conn.execute("""SELECT ob.sheet_no,ob.row_no,ob.operation_id,v.cells,ss.layout->'sheets'->(v.sheet_no-1) AS sheet
                 FROM operation_observations ob JOIN source_row_versions v ON v.id=ob.row_version_id
                 JOIN source_schemas ss ON ss.id=v.schema_id WHERE ob.projection_id=%s AND ob.product_id=%s AND (%s::text[] IS NULL OR ob.operation_label=ANY(%s::text[]))
                 ORDER BY ob.sheet_no,ob.row_no LIMIT %s OFFSET %s""",(projection,product,ops,ops,limit,offset)).fetchall()
            result=[]
            for row in rows:
                result.append({"sheet":row["sheet"]["name"],"row":row["row_no"],"operation_id":row["operation_id"],
                   "fields":[{"index":c["index"],"label":heading(c["header"]) or ("Ручной план из Excel" if i==0 else f"Столбец {c['index']}"),
                              "header":c["header"],"cell":row["cells"][i]} for i,c in enumerate(row["sheet"]["columns"])]})
            return {"projection":projection,"total":total,"offset":offset,"observations":result}

    def history(self,scope,product,offset=0,limit=20):
        scope,product=uuid(scope),uuid(product)
        if not 1<=limit<=50 or not 0<=offset<=100000:raise ValueError("page")
        with self.read() as conn:
            if not conn.execute("SELECT 1 FROM scope_product_state WHERE scope_id=%s AND product_id=%s",(scope,product)).fetchone():raise KeyError("product_not_found")
            events=conn.execute("""SELECT e.id,e.kind,e.before_value,e.after_value,e.detected_at,e.projection_id,i.source_at,i.actor
                FROM change_events e JOIN projection_versions pv ON pv.id=e.projection_id
                JOIN source_snapshots s ON s.id=pv.snapshot_id JOIN imports i ON i.id=s.import_id
                WHERE pv.scope_id=%s AND e.product_id=%s ORDER BY e.detected_at DESC,e.id LIMIT %s OFFSET %s""",(scope,product,limit,offset)).fetchall()
            local=conn.execute("""SELECT revision,actor,state,changed_at FROM product_local_history
                WHERE product_id=%s ORDER BY revision DESC LIMIT %s OFFSET %s""",(product,limit,offset)).fetchall()
            comments=conn.execute("""SELECT id,actor,body,created_at FROM product_comments
                WHERE product_id=%s ORDER BY created_at DESC,id LIMIT %s OFFSET %s""",(product,limit,offset)).fetchall()
            return {"events":events,"local":local,"comments":comments,"offset":offset,"limit":limit}
