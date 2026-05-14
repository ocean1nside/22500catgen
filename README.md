# 22500catgen

Генерация иконок категорий (BFL Flux), промпты в `llm_v2`, постобработка фона через `rembg` отдельным скриптом.

Репозиторий: [github.com/ocean1nside/22500catgen](https://github.com/ocean1nside/22500catgen)

## Структура

| Путь | Назначение |
|------|------------|
| `category_icon_engine/` | Python: конфиг, `requirements.txt`, скрипты запуска |
| `llm_v2/` | Рабочий `category_grouped_prompts.jsonl` для генерации |
| `llm_v/` | Исходники для OpenAI describe (если используешь) |
| `semantic_category_files/` | Вспомогательные CSV/шаблоны семантики |

Артефакты (`output/`, `runs/`), venv и секреты в git не входят.

## Быстрый старт на новом ПК

### 1. Клонирование

```powershell
git clone https://github.com/ocean1nside/22500catgen.git
Set-Location 22500catgen
```

### 2. Python 3.12+ и venv

```powershell
Set-Location category_icon_engine
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
pip install -r requirements.txt
```

Если `Activate.ps1` блокируется:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

### 3. Конфиг и секреты

```powershell
Copy-Item config.example.yaml config.yaml
```

В **корне репозитория** (рядом с `category_icon_engine`, не внутри него) создай текстовые файлы:

- `flaxapi` — одна строка: API-ключ BFL (или задай переменную `BFL_API_KEY`).
- `openaiapi` — одна строка: ключ OpenAI (если пользуешься describe).

Положи **SQL-дамп** категорий в корень репо под именем `catalog_dump.sql` **или** поправь в `config.yaml` путь `sql_path` (генерация по jsonl всё равно читает имена из SQL для подписей).

Пути в `config.example.yaml` заданы **относительно каталога `category_icon_engine`** (откуда вызывается `python`).

### 4. Запуск

Всегда из `category_icon_engine` с активированным venv:

```powershell
Set-Location …\22500catgen\category_icon_engine
python -u run_generate_photos.py
python -u run_strip_background_run.py
```

Другой jsonl:

```powershell
python -u run_generate_photos.py --jsonl ..\llm_v2\category_grouped_prompts.jsonl
```

Rembg без меню:

```powershell
python -u run_strip_background_run.py --run-id YYYYMMDD_HHMMSS
```

## Первый пуш с машины разработки

Если репозиторий уже инициализирован локально:

```powershell
Set-Location …\22500catgen
git remote add origin https://github.com/ocean1nside/22500catgen.git
git branch -M main
git push -u origin main
```

При пустом remote на GitHub достаточно одного `push` с веткой `main`.
