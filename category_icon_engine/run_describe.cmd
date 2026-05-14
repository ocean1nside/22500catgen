@echo off
REM OpenAI: generated_description -> llm_v2 (после каждой строки flush, см. openai_describe в config.yaml)
cd /d "%~dp0"
set PYTHONUNBUFFERED=1
title OpenAI describe
echo.
echo  Итоговый jsonl: см. openai_describe.output_jsonl_path в config.yaml
echo  Живой дубль строк: runs\describe_openai_progress.jsonl  (открой в редакторе, если llm_v2 "залип")
echo.
.venv\Scripts\python.exe -u run_openai_descriptions.py --config config.yaml
echo.
echo  Код выхода: %ERRORLEVEL%
pause
