# Обновление

Обязательный протокол в PROJECT_SPEC §6 и STORAGE_ARCHITECTURE §8. До этапа 9 полноценный updater не принят. Никаких обновлений на floating main, глобального prune или разрушительного rollback после новых записей. Фактические команды и доказательства добавляются по мере реализации.

Этап 1: `sudo python3 -m infrastructure.host.preflight --config /opt/print/config/deployment.env --mode update` из current. Измеряет FS/inode, root, storage, Docker и стандартный containerd, проверяет mount identity, суммирует peak по устройству и блокирует небезопасный ресурсный план. Не полная updater reservation: после выхода exclusive root flock освобождается. Реальное обновление ещё запрещено до этапа 9; updater должен удерживать lock/maintenance и учитывать фактические active reservations, release manifest и backup/rollback footprint.
