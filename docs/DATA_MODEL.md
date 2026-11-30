# Логическая модель данных

Не утверждает физический SQL до этапа 2. UUID стабильны; внешние номера — текст, включая ведущие нули. Ключи ограничены источником, а присутствие — scope.

| Слой | Сущности и связи |
|---|---|
| Источники | sources 1:N source_scopes; source_schemas содержит версию маппинга, порядок листов/колонок; imports содержит попытки, hash bytes/content/order, автора, охват, дату/версию и outcome; source_snapshots содержит принятый immutable снимок; snapshot_membership связывает snapshot с source_row_versions, позиция лист/строка, кратность; source_row_versions хранит типы, значения, формулы как данные и cache value при наличии, пустые/неизвестные поля; равенство проверяется помимо хеша |
| Проекция | orders → products → operations/operation_observations; identity_mappings связывает raw и stable UUID; presence по scope; first_seen/last_seen и provenance; rule_versions и projection_versions; change_events с before/after, detected_at отдельно от времени 1С |
| Локальные данные | production_plans, product_comments, manual statuses, priorities, assignments, revision/author; optimistic lock, явное очищение отличается от отсутствия плана; merge/split только с разрешением конфликтов |
| Сервисные | users, roles, permissions, audit_events, saved_views, export_presets (версия схемы/правил), jobs, storage_registry, storage_reservations, storage_metrics; durable host update journal отдельно от PG |

Уникальность номера продукции в рамках источника предварительна. Заявка может включать несколько позиций, позиция — несколько наблюдений, одинаковое имя операции не является ID. Не суммировать тираж на уровне наблюдений. Не удалять идентичные строки как технический дубль без утверждения; сохранять мультимножество и порядок. Новизна относительно импорта/периода, не вечный флаг. Исторический снимок не заменяет актуальный. Отсутствие при полном scope — отдельный признак, при частичном не меняется. Старые события неизменяемы. Хранить логическую реконструкцию, не бинарный оригинал или полные XML/ZIP. Все записи PG оцениваются с WAL/index/temp и резервом.
