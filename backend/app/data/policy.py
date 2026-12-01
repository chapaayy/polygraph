"""Preliminary production status policy, shared by table and export.

No confirmed completion vocabulary exists. Unknown is deliberately not
equivalent to completed or explicitly incomplete. No inference from absence.
"""
VERSION="provisional-2"
CATEGORIES={
    "new":"Впервые в выбранном импорте / периоде",
    "incomplete":"Явно невыполненные (по настроенному правилу)",
    "unknown":"Неизвестный статус выполнения",
    "completed":"Явно выполненные (по настроенному правилу)",
    "present":"Присутствуют в выгрузке",
    "absent":"Отсутствуют в полной выгрузке",
    "overdue_plan":"Просрочен ручной план",
    "overdue_source":"Просрочен срок 1С",
}
def completion_expr():
    # Explicit actual date or local status mapping. No inference from absence.
    return """CASE WHEN l.actual_date IS NOT NULL THEN 'completed' WHEN coalesce(rs.config->'completed_statuses','[]'::jsonb) ? l.manual_status THEN 'completed'
      WHEN coalesce(rs.config->'incomplete_statuses','[]'::jsonb) ? l.manual_status THEN 'incomplete'
      ELSE 'unknown' END"""

def completion_sql(kind):
    if kind not in ("unknown","incomplete","completed"):raise ValueError("completion category")
    return "(" + completion_expr() + ") = '" + kind + "'"

def category_sql(kind,overdue_source):
    if kind in ("unknown","incomplete","completed"):return completion_sql(kind)
    if kind=="present":return "st.presence='present'"
    if kind=="absent":return "st.presence='absent'"
    if kind=="overdue_plan":return "coalesce(l.agreed_date,l.plan_date) < %(today)s::date"
    if kind=="overdue_source":return overdue_source
    if kind=="new":
        return """EXISTS (SELECT 1 FROM change_events e JOIN projection_versions ep ON ep.id=e.projection_id
            JOIN source_snapshots es ON es.id=ep.snapshot_id JOIN imports ei ON ei.id=es.import_id
            WHERE ep.scope_id=st.scope_id AND e.product_id=st.product_id AND e.kind='first_seen'
            AND (CASE WHEN %(new_from)s::date IS NOT NULL OR %(new_to)s::date IS NOT NULL
              THEN (%(new_from)s::date IS NULL OR (ei.source_at AT TIME ZONE 'Europe/Samara')::date >= %(new_from)s::date)
                AND (%(new_to)s::date IS NULL OR (ei.source_at AT TIME ZONE 'Europe/Samara')::date <= %(new_to)s::date)
              ELSE CASE WHEN coalesce((rs.config->>'new_days')::integer,0)=0
                THEN ep.snapshot_id=(SELECT snapshot_id FROM scope_current WHERE scope_id=st.scope_id)
                ELSE (ei.source_at AT TIME ZONE 'Europe/Samara')::date BETWEEN
                   (SELECT (source_at AT TIME ZONE 'Europe/Samara')::date FROM scope_current WHERE scope_id=st.scope_id)-((rs.config->>'new_days')::integer-1)
                   AND (SELECT (source_at AT TIME ZONE 'Europe/Samara')::date FROM scope_current WHERE scope_id=st.scope_id) END END))"""
    raise ValueError("category")


def completion_label(row):
    # Display shares the current policy; no renderer-owned business decisions.
    return {'completed':'Выполнено','incomplete':'Невыполнено','unknown':'Неизвестно'}[row.get('completion','unknown')]
