"""Preliminary production status policy, shared by table and export.

No confirmed completion vocabulary exists. Unknown is deliberately not
equivalent to completed or explicitly incomplete. No inference from absence.
"""
VERSION="provisional-1"
CATEGORIES={
    "new":"Впервые в выбранном импорте / периоде",
    "incomplete":"Явно невыполненные (правило пока не подтверждено)",
    "unknown":"Неизвестный статус выполнения",
    "completed":"Явно выполненные (правило пока не подтверждено)",
    "present":"Присутствуют в выгрузке",
    "absent":"Отсутствуют в полной выгрузке",
    "overdue_plan":"Просрочен ручной план",
    "overdue_source":"Просрочен срок 1С",
}
def completion_sql(kind):
    if kind=="unknown":return "TRUE"
    if kind in ("incomplete","completed"):return "FALSE"
    raise ValueError("completion category")

def category_sql(kind,overdue_source):
    if kind in ("unknown","incomplete","completed"):return completion_sql(kind)
    if kind=="present":return "st.presence='present'"
    if kind=="absent":return "st.presence='absent'"
    if kind=="overdue_plan":return "l.plan_kind='date' AND l.plan_date < %(today)s::date"
    if kind=="overdue_source":return overdue_source
    if kind=="new":
        return """EXISTS (SELECT 1 FROM change_events e JOIN projection_versions ep ON ep.id=e.projection_id
            JOIN source_snapshots es ON es.id=ep.snapshot_id JOIN imports ei ON ei.id=es.import_id
            WHERE ep.scope_id=st.scope_id AND e.product_id=st.product_id AND e.kind='first_seen'
            AND (CASE WHEN %(new_from)s::date IS NOT NULL OR %(new_to)s::date IS NOT NULL
              THEN (%(new_from)s::date IS NULL OR (ei.source_at AT TIME ZONE 'Europe/Samara')::date >= %(new_from)s::date)
                AND (%(new_to)s::date IS NULL OR (ei.source_at AT TIME ZONE 'Europe/Samara')::date <= %(new_to)s::date)
              ELSE ep.snapshot_id=(SELECT snapshot_id FROM scope_current WHERE scope_id=st.scope_id) END))"""
    raise ValueError("category")


def completion_label(row):
    # Display shares the current policy; no renderer-owned business decisions.
    return 'Неизвестно'
