"""Synthetic workbook only. No data from the private example."""
from datetime import datetime, time
from pathlib import Path
import argparse
from openpyxl import Workbook

HEADERS = [None, "Номер", "Контрагент", "Менеджер", "ШаблонПродукции", "Бренд", "Тираж", "Длина", "Ширина", "Дата", "Дата исполнения", "Время исполнения", "В производстве с", "Операция", "Статус операции", "Следующая операция", "Взял в работу", "Заявка"]
def generate(path: Path):
    wb = Workbook()
    ws = wb.active
    ws.title = "Synthetic"
    ws.append(HEADERS)
    plans = [30.11]*11 + [1.12] + [2.12]*2 + [3.12]*5 + [4.12] + ["дек"]*6 + [datetime(2026,12,14)]*3 + [10.12]*4
    ops = ["Печать", "Резка", "Ламинация", "Приладка", "Комплектовка", "Биговка", "Фальцовка", "Перфорация", "Сборка", "Упаковка"]
    for i, plan in enumerate(plans):
        p = min(i,31)
        # 32 products, 21 orders; last product has two distinct observations.
        o = p % 21
        ws.append([plan, f"{900001+p:09d}", f"Тестовый клиент {o+1}", f"Менеджер {o%3+1}", "Тестовая продукция", "Тест" if p == 0 else None, 100+p, 20, 10, datetime(2026,11,20), datetime(2026,12,1), time(0) if i<20 else time(12), datetime(2026,11,21), ops[i%10], "В работу", "Упаковка", None, f"TEST-{o+1:04d} от 20.11.2026"])
    wb.save(path)
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    generate(parser.parse_args().output)
