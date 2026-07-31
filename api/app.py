"""
Ditto REST API — FastAPI

Эндпоинты по спецификации из main.py:

PUT  /login       — сохранить CF_KEY / CF_SECRET на время сессии
PUT  /contest     — задать contestId + groupId
PUT  /languages   — список анализируемых языков
PUT  /threshold   — пороговое значение score

GET  /start       — запустить полный pipeline
GET  /status      — текущее состояние pipeline
GET  /log         — последние строки лога

POST /solution    — загрузить новое решение и проверить его против уже сохранённых

Запуск:
    uvicorn api.app:app --host 0.0.0.0 --port 8000 --reload
"""

from __future__ import annotations

import os
import threading
from enum import Enum
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from core.pipeline import Pipeline
from report.generator import ReportGenerator
from logger_config import get_logger

logger = get_logger(__name__)

app = FastAPI(
    title="Ditto — Code Plagiarism Detector",
    description="API для проверки решений Codeforces на плагиат",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Session state (in-memory; живёт до перезапуска)
# ---------------------------------------------------------------------------

class PipelineStatus(str, Enum):
    IDLE       = "idle"
    RUNNING    = "running"
    DONE       = "done"
    ERROR      = "error"


class SessionState:
    def __init__(self):
        self.cf_key:    str  = os.getenv("CF_KEY", "")
        self.cf_secret: str  = os.getenv("CF_SECRET", "")
        self.contest_id: str = ""
        self.group_id:   str = ""
        self.languages: list[str] = ["py"]
        self.threshold: float = 0.75
        self.status: PipelineStatus = PipelineStatus.IDLE
        self.error:  str = ""
        self.pipeline: Optional[Pipeline] = None
        self._lock = threading.Lock()


state = SessionState()


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class LoginBody(BaseModel):
    cf_key:    str
    cf_secret: str

class ContestBody(BaseModel):
    contest_id: str
    group_id:   str = ""

class LanguagesBody(BaseModel):
    languages: list[str]

class ThresholdBody(BaseModel):
    threshold: float

class SolutionBody(BaseModel):
    code:     str
    language: str
    problem_name: str = "unknown"
    author_name:  str = "unknown"


# ---------------------------------------------------------------------------
# PUT endpoints — конфигурация
# ---------------------------------------------------------------------------

@app.put("/login", summary="Установить ключи Codeforces API")
def login(body: LoginBody):
    with state._lock:
        state.cf_key    = body.cf_key
        state.cf_secret = body.cf_secret
        state.pipeline  = None          # сбросить pipeline — ключи изменились
    return {"ok": True}


@app.put("/contest", summary="Задать контест для анализа")
def set_contest(body: ContestBody):
    with state._lock:
        state.contest_id = body.contest_id
        state.group_id   = body.group_id
    return {"ok": True, "contest_id": body.contest_id, "group_id": body.group_id}


@app.put("/languages", summary="Задать список анализируемых языков")
def set_languages(body: LanguagesBody):
    supported = {"py", "c++"}
    unknown = [l for l in body.languages if l not in supported]
    if unknown:
        raise HTTPException(400, f"Неизвестные языки: {unknown}. Поддерживаются: {supported}")
    with state._lock:
        state.languages = body.languages
    # Обновить конфиг — ASTEncoder и SimilarityEngine читают его при запуске
    import core.config as cfg
    cfg.INCLUDING_LANGUAGE = tuple(body.languages)
    return {"ok": True, "languages": body.languages}


@app.put("/threshold", summary="Задать пороговое значение score")
def set_threshold(body: ThresholdBody):
    if not 0.0 <= body.threshold <= 1.0:
        raise HTTPException(400, "threshold должен быть от 0.0 до 1.0")
    with state._lock:
        state.threshold = body.threshold
    return {"ok": True, "threshold": body.threshold}


# ---------------------------------------------------------------------------
# GET /start — запуск pipeline
# ---------------------------------------------------------------------------

def _run_pipeline():
    with state._lock:
        state.status = PipelineStatus.RUNNING
        state.error  = ""

    try:
        pipeline = Pipeline(threshold=state.threshold)
        pipeline.collector.cf_key    = state.cf_key
        pipeline.collector.cf_secret = state.cf_secret
        pipeline.run(
            contest_id=state.contest_id,
            group_id=state.group_id,
        )
        with state._lock:
            state.pipeline = pipeline
            state.status   = PipelineStatus.DONE
    except Exception as e:
        logger.error(f"Pipeline error: {e}", exc_info=True)
        with state._lock:
            state.status = PipelineStatus.ERROR
            state.error  = str(e)


@app.get("/start", summary="Запустить pipeline в фоне")
def start(background_tasks: BackgroundTasks):
    if not state.cf_key or not state.cf_secret:
        raise HTTPException(400, "Сначала установите CF ключи через PUT /login")
    if not state.contest_id:
        raise HTTPException(400, "Сначала задайте контест через PUT /contest")
    if state.status == PipelineStatus.RUNNING:
        raise HTTPException(409, "Pipeline уже запущен")
    background_tasks.add_task(_run_pipeline)
    return {"ok": True, "message": "Pipeline запущен в фоновом режиме"}


# ---------------------------------------------------------------------------
# GET /status
# ---------------------------------------------------------------------------

@app.get("/status", summary="Текущее состояние pipeline")
def get_status():
    return {
        "status":     state.status,
        "contest_id": state.contest_id,
        "group_id":   state.group_id,
        "threshold":  state.threshold,
        "languages":  state.languages,
        "error":      state.error,
    }


# ---------------------------------------------------------------------------
# GET /log
# ---------------------------------------------------------------------------

@app.get("/log", summary="Последние строки лога")
def get_log(lines: int = 100):
    log_path = Path("logs/app.log")
    if not log_path.exists():
        return {"lines": []}
    with open(log_path, encoding="utf-8", errors="replace") as f:
        all_lines = f.readlines()
    return {"lines": all_lines[-lines:]}


# ---------------------------------------------------------------------------
# GET /report — отчёт после завершения pipeline
# ---------------------------------------------------------------------------

def _make_report_gen() -> ReportGenerator:
    """Создать ReportGenerator с текущими параметрами сессии."""
    return ReportGenerator(
        threshold=state.threshold,
        group_id=state.group_id,
        contest_id=state.contest_id,
    )


@app.get("/report/text", summary="Текстовый отчёт о подозрительных парах")
def report_text():
    if state.status not in (PipelineStatus.DONE,):
        raise HTTPException(400, "Pipeline ещё не завершён")
    return {"report": _make_report_gen().generate_text()}


@app.get("/report/json", summary="JSON отчёт о подозрительных парах")
def report_json():
    if state.status not in (PipelineStatus.DONE,):
        raise HTTPException(400, "Pipeline ещё не завершён")
    import json
    return json.loads(_make_report_gen().generate_json())


# ---------------------------------------------------------------------------
# POST /solution — инкрементальная проверка нового решения
# ---------------------------------------------------------------------------

@app.post("/solution", summary="Добавить новое решение и проверить на схожесть")
def add_solution(body: SolutionBody):
    """
    Принимает код, сохраняет его в БД как новый сабмит и запускает
    сравнение только этого решения против уже сохранённых.
    """
    import sqlite3
    from core.config import DB_PATH
    from utils.file_utils import use_comments, code_type_definition

    lang     = code_type_definition(body.language)
    comments = use_comments(body.code, lang)
    contest_id = int(state.contest_id) if state.contest_id.isdigit() else 0

    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS submissions (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                contest_id    INTEGER NOT NULL,
                author_id     INTEGER NOT NULL,
                author_name   TEXT,
                problem_name  TEXT NOT NULL,
                problem_index TEXT NOT NULL,
                code          TEXT NOT NULL,
                language      TEXT NOT NULL,
                comments      INTEGER,
                verdict       TEXT NOT NULL,
                points        INTEGER
            )
        """)
        cursor.execute("""
            INSERT INTO submissions
                (contest_id, author_id, author_name, problem_name,
                 problem_index, code, language, comments, verdict, points)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            contest_id, 0, body.author_name,
            body.problem_name, body.problem_name,
            body.code, lang, comments, "NEW", 0,
        ))
        new_id = cursor.lastrowid

    # Перезапускаем только шаги 2–4 (не fetch) чтобы включить новое решение
    background_task = threading.Thread(target=_run_pipeline, daemon=True)
    background_task.start()

    return {
        "ok": True,
        "new_submission_id": new_id,
        "message": "Решение добавлено, перезапущена проверка схожести",
    }
