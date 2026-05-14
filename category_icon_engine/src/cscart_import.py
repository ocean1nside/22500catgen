"""
Этап 2 (заготовка): привязка файлов к CS-Cart.

Варианты на проде:
1) Архив + импорт через админку / модуль массового импорта (меньше риска сломать БД).
2) Admin REST API CS-Cart: загрузка в /images/ и обновление категории (нужны права, throttle).
3) Прямой SQL + копирование в var/files/... — быстро, но хрупко (версии схемы, image_links).

Манифест JSONL из pipeline (category_id, local_path) — единый источник правды для любого варианта.
"""


def apply_from_manifest_stub(manifest_jsonl: str) -> None:
    raise NotImplementedError("Реализуем после выбора способа импорта")
