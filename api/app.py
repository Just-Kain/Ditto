"""Ditto REST API. Страницы загрузки и обзора доступны по / и /overview.
Форматы запросов опубликованы в /docs, сценарии работы описаны в README.md.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from enum import Enum
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, BackgroundTasks, Body, Request, Response
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from core.config import DB_PATH
from data.repositories.contest_groups import load_groups, save_group
from core.models import FeatureVector
from core.pipeline import Pipeline
from data.collectors.local.LocalCollector import LocalCollector
from data.repositories.candidate_repository import SimilarityCandidateRepository
from data.repositories.result_repository import SimilarityResultRepository
from parsing.encoder import ASTEncoder
from ranking.scorer import Ranker
from similarity.engine import compare_pair
from utils.file_utils import code_type_definition, use_comments
from report.generator import ReportGenerator, submission_url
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
        self.progress = None
        self.error:  str = ""
        self.pipeline: Optional[Pipeline] = None
        self._lock = threading.Lock()


state = SessionState()
analysis_lock = threading.Lock()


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
    if not body.contest_id.isascii() or not body.contest_id.isdigit():
        raise HTTPException(422, "ID контеста должен быть числом")
    group = body.group_id.strip()
    if group and not (group.isascii() and group.isalnum()):
        raise HTTPException(422, "Некорректный код группы")
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        save_group(conn, body.contest_id, group)
        group = group or load_groups(conn).get(int(body.contest_id), "")
    with state._lock:
        state.contest_id = body.contest_id
        state.group_id   = group
    return {"ok": True, "contest_id": body.contest_id, "group_id": group}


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

class RunBody(ContestBody):
    cf_key: str = ""
    cf_secret: str = ""


def _stage(label):
    with state._lock:
        previous = state.progress
        state.progress = {"stage": label, "step": previous["step"] + 1, "total": 5}


def _run_pipeline(contest_id, group_id, key, secret, threshold):
    try:
        pipeline = Pipeline(threshold=threshold)
        pipeline.collector.cf_key = key
        pipeline.collector.cf_secret = secret
        pipeline.run(contest_id, group_id, on_stage=_stage)
        with state._lock:
            state.pipeline = pipeline
            state.status = PipelineStatus.DONE
    except Exception as exc:
        # HTTP exceptions may contain a signed request URL.
        with state._lock:
            stage = state.progress["stage"]
            state.error = f"Сбой на этапе «{stage}» ({type(exc).__name__})"
            state.status = PipelineStatus.ERROR
        logger.error(state.error)
    finally:
        analysis_lock.release()


def _start_cf(background_tasks, body=None):
    if not analysis_lock.acquire(blocking=False):
        raise HTTPException(409, "Уже выполняется прогон")
    try:
        key, secret = state.cf_key, state.cf_secret
        if body and (body.cf_key or body.cf_secret):
            key, secret = body.cf_key.strip(), body.cf_secret.strip()
        if not key or not secret:
            raise HTTPException(400, "Введите ключ API и секрет Codeforces")
        if body:
            set_contest(body)
        with state._lock:
            if not state.contest_id:
                raise HTTPException(400, "Укажите контест")
            state.cf_key, state.cf_secret = key, secret
            state.progress = {"stage": "Подготовка", "step": 0, "total": 5}
            state.status = PipelineStatus.RUNNING
            state.error = ""
            background_tasks.add_task(_run_pipeline, state.contest_id, state.group_id,
                                      key, secret, state.threshold)
    except Exception:
        analysis_lock.release()
        raise
    return {"ok": True}


@app.get("/start", summary="Запустить настроенный прогон")
def start(background_tasks: BackgroundTasks):
    return _start_cf(background_tasks)


@app.post("/start", status_code=202, summary="Запустить прогон из формы Codeforces")
def start_from_form(body: RunBody, background_tasks: BackgroundTasks):
    return _start_cf(background_tasks, body)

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
        "progress": state.progress,
        "credentials_configured": bool(state.cf_key and state.cf_secret),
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
    return _add_solution(body, None)


def _add_solution(body: SolutionBody, selected_contest: int | None):
    language = code_type_definition(body.language)
    if language not in {"py", "c++"} or not body.code.strip():
        raise HTTPException(422, "Нужны непустой код и поддерживаемый язык")
    if not analysis_lock.acquire(blocking=False):
        raise HTTPException(409, "Дождитесь окончания текущей проверки")
    try:
        with state._lock:
            contest = state.contest_id if selected_contest is None else str(selected_contest)
        if contest and not contest.isdigit():
            raise HTTPException(422, "ID контеста должен быть числом")
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            result = _compare_upload(conn, int(contest or 0), body, language)
        with state._lock:
            state.status = PipelineStatus.DONE
            state.error = ""
            state.progress = None
        return result
    finally:
        analysis_lock.release()


def _compare_upload(conn, contest_id, body, language):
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
    # Accept both the Codeforces problem title and its contest index.
    problems = cursor.execute("""
        SELECT DISTINCT problem_name, problem_index FROM submissions
        WHERE contest_id = ? AND (problem_name = ? OR problem_index = ?)
    """, (contest_id, body.problem_name, body.problem_name)).fetchall()
    if len(problems) > 1:
        raise HTTPException(422, "Неоднозначное название или индекс задачи")
    name, index = problems[0] if problems else (body.problem_name, body.problem_name)
    previous = cursor.execute("""
        SELECT id, code FROM submissions
        WHERE contest_id = ? AND problem_name = ? AND language = ?
          AND TRIM(author_name) != '' AND TRIM(?) != '' AND TRIM(author_name) != TRIM(?)
        ORDER BY id
    """, (contest_id, name, language, body.author_name, body.author_name)).fetchall()
    # Reserve negative IDs for uploads to avoid collisions with future CF IDs.
    new_id = cursor.execute("SELECT MIN(0, COALESCE(MIN(id), 0)) - 1 FROM submissions").fetchone()[0]
    existing = cursor.execute("""
        SELECT id FROM submissions WHERE contest_id = ? AND problem_name = ?
        AND language = ? AND author_name = ? AND code = ? AND verdict = 'NEW' AND id < 0
    """, (contest_id, name, language, body.author_name, body.code)).fetchone()
    if existing:
        return {"ok": True, "new_submission_id": existing[0], "message": "Решение уже проверено"}

    cursor.execute("""
        INSERT INTO submissions (id, contest_id, author_id, author_name, problem_name,
            problem_index, code, language, comments, verdict, points)
        VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?, 'NEW', 0)
    """, (new_id, contest_id, body.author_name, name, index, body.code, language,
          use_comments(body.code, language)))

    encoder = ASTEncoder()
    def vector(sub_id, code):
        tree = next(encoder.gen_ast(language, [code], [sub_id]), None)
        return FeatureVector(sub_id, tree, code, len(code))

    uploaded = vector(new_id, body.code)
    results = [compare_pair((vector(sub_id, code), uploaded)) for sub_id, code in previous]
    candidates = Ranker().rate(results) if results else []
    SimilarityResultRepository().append(cursor, results)
    SimilarityCandidateRepository().append(cursor, candidates)
    return {"ok": True, "new_submission_id": new_id, "compared": len(results),
            "message": "Проверка завершена"}


@app.post("/solution/file", summary="Сравнить файл с сохранёнными решениями")
def upload_solution(filename: str, problem_name: str,
                    content: bytes = Body(media_type="application/octet-stream"),
                    author_name: str | None = None, contest_id: int | None = None):
    path = Path(filename)
    language = LocalCollector.LANG_BY_EXT.get(path.suffix.lower().lstrip("."))
    if language is None:
        raise HTTPException(422, "Неподдерживаемое расширение файла")
    try:
        code = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            code = content.decode("cp1251")
        except UnicodeDecodeError:
            raise HTTPException(422, "Используйте кодировку UTF-8 или Windows-1251")
    return _add_solution(SolutionBody(code=code, language=language, problem_name=problem_name,
                                     author_name=author_name or path.stem), contest_id)


@app.get("/", include_in_schema=False)
def upload_page():
    return FileResponse(Path(__file__).with_name("upload.html"), media_type="text/html")


@app.get("/problems", summary="Список задач с загруженными решениями")
def loaded_problems():
    problems = []
    if DB_PATH.is_file():
        with sqlite3.connect(DB_PATH) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='submissions'").fetchone():
                rows = conn.execute("""
                    SELECT DISTINCT contest_id, problem_index, problem_name
                    FROM submissions ORDER BY contest_id DESC, problem_index, problem_name
                """)
                problems = [{"contest": contest, "index": index, "name": name}
                            for contest, index, name in rows]
    return {"current_contest": state.contest_id, "problems": problems}

@app.get("/overview", include_in_schema=False)
def overview_page():
    return FileResponse(Path(__file__).with_name("overview.html"), media_type="text/html")


@app.get("/overview/data", summary="Сохранённые решения и все оценки сходства")
def overview_data():
    data = {"threshold": state.threshold, "solutions": [], "pairs": []}
    if not DB_PATH.is_file():
        return data
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "submissions" in tables:
            conn.row_factory = sqlite3.Row
            data["solutions"] = [dict(row) for row in conn.execute("""
                SELECT id, contest_id, problem_index, problem_name, author_name, language, verdict, points, DENSE_RANK() OVER (ORDER BY code COLLATE BINARY) AS code_group
                FROM submissions ORDER BY contest_id DESC, problem_index, author_name, id
            """)]
            groups = load_groups(conn)
            for solution in data["solutions"]:
                cid, sid = solution["contest_id"], solution["id"]
                if not cid or sid < 0 or solution["verdict"] in {"LOCAL", "NEW"}:
                    solution["url"] = f"/solutions/{sid}/source"
                else:
                    group = groups.get(cid, "")
                    solution["url"] = submission_url(cid, sid, group)
                del solution["verdict"]
        if {"candidate", "submissions"} <= tables:
            data["pairs"] = [tuple(row) for row in conn.execute("""
                SELECT c.sub_id_a, c.sub_id_b, c.score FROM candidate c
                JOIN submissions a ON a.id = c.sub_id_a
                JOIN submissions b ON b.id = c.sub_id_b
                WHERE TRIM(a.author_name) != '' AND TRIM(b.author_name) != ''
                  AND TRIM(a.author_name) != TRIM(b.author_name)
                  AND a.contest_id = b.contest_id AND a.problem_index = b.problem_index
                  AND a.language = b.language
                ORDER BY c.score DESC, c.sub_id_a, c.sub_id_b
            """)]
    return data


@app.post("/overview/run", status_code=202, summary="Пересчитать сходство сохранённых решений")
def start_saved_analysis(background_tasks: BackgroundTasks):
    if not DB_PATH.is_file():
        raise HTTPException(400, "Сначала загрузите решения")
    if not analysis_lock.acquire(blocking=False):
        raise HTTPException(409, "Уже выполняется проверка")
    state.status = PipelineStatus.RUNNING
    state.error = ""
    state.progress = None
    background_tasks.add_task(_run_saved_analysis)
    return {"ok": True}


def _run_saved_analysis():
    from itertools import groupby
    from operator import itemgetter

    try:
        encoder = ASTEncoder()
        ranks = SimilarityCandidateRepository()
        details = SimilarityResultRepository()
        ranker = Ranker()
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("""
                SELECT contest_id, problem_index, language, id, code, TRIM(author_name) FROM submissions
                WHERE TRIM(author_name) != ''
                ORDER BY contest_id, problem_index, language, id
            """)
            cursor = conn.cursor()
            details.append(cursor, [])
            ranks.append(cursor, [])
            cursor.execute("DELETE FROM similarity_results")
            cursor.execute("DELETE FROM candidate")
            for (_, _, language), group in groupby(rows, key=itemgetter(0, 1, 2)):
                previous = []
                for _, _, _, sub_id, code, author in group:
                    tree = next(encoder.gen_ast(language, [code], [sub_id]), None)
                    vector = FeatureVector(sub_id, tree, code, len(code))
                    results = [compare_pair((other, vector)) for other, owner in previous if owner != author]
                    if results:
                        details.append(cursor, results)
                        ranks.append(cursor, ranker.rate(results))
                    previous.append((vector, author))
        state.status = PipelineStatus.DONE
    except Exception as exc:
        logger.exception("Ошибка общего прогона")
        state.error = str(exc)
        state.status = PipelineStatus.ERROR
    finally:
        analysis_lock.release()


@app.get("/solutions/{solution_id}/source", response_class=PlainTextResponse, summary="Открыть сохранённый код")
def saved_source(solution_id: int):
    with sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True) as conn:
        row = conn.execute("SELECT code FROM submissions WHERE id = ?", (solution_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Решение не найдено")
    return PlainTextResponse(row[0], headers={"X-Content-Type-Options": "nosniff"})


@app.post("/report/docx", summary="Скачать протокол по отмеченным работам")
def download_protocol(solution_ids: list[int], request: Request, threshold: float | None = None):
    from report.protocol import protocol_docx

    ids = list(dict.fromkeys(solution_ids))
    if not ids:
        raise HTTPException(422, "Отметьте хотя бы одно решение")
    cutoff = state.threshold if threshold is None else threshold
    if not 0 <= cutoff <= 1:
        raise HTTPException(422, "Порог должен быть от 0 до 1")
    works = {}
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        groups = load_groups(conn)
        for sid in ids:
            row = conn.execute("""
                SELECT id, contest_id, verdict, author_name, problem_index, code
                FROM submissions WHERE id = ?
            """, (sid,)).fetchone()
            if row is None:
                raise HTTPException(404, f"Решение {sid} не найдено")
            cid = row["contest_id"]
            if not cid or sid < 0 or row["verdict"] in {"LOCAL", "NEW"}:
                url = str(request.url_for("saved_source", solution_id=sid))
            else:
                url = submission_url(cid, sid, groups.get(cid, ""))
            works[sid] = (row, url)
        members = {}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='candidate'").fetchone():
            conn.execute("CREATE TEMP TABLE selected_ids (id INTEGER PRIMARY KEY)")
            conn.executemany("INSERT INTO selected_ids VALUES (?)", ((sid,) for sid in ids))
            pairs = conn.execute("""
                SELECT c.sub_id_a, c.sub_id_b FROM candidate c
                JOIN selected_ids x ON x.id = c.sub_id_a
                JOIN selected_ids y ON y.id = c.sub_id_b
                JOIN submissions a ON a.id = x.id JOIN submissions b ON b.id = y.id
                WHERE c.score >= ? AND a.contest_id = b.contest_id
                  AND a.problem_index = b.problem_index AND a.language = b.language
                  AND TRIM(a.author_name) != '' AND TRIM(b.author_name) != ''
                  AND TRIM(a.author_name) != TRIM(b.author_name)
                ORDER BY c.score DESC, c.sub_id_a, c.sub_id_b
            """, (cutoff,))
            for lead, child in pairs:
                members.setdefault(lead, [lead]).append(child)
    sections = [[works[sid] for sid in group] for group in members.values()]
    grouped = {sid for group in members.values() for sid in group}
    sections.extend([work] for sid, work in works.items() if sid not in grouped)
    return Response(protocol_docx(sections),
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": 'attachment; filename="protocol.docx"'})

@app.post("/report/shared", summary="Отправить отмеченные решения хосту")
def send_shared_selection(solution_ids: list[int]):
    ids = list(dict.fromkeys(solution_ids))
    if not ids:
        raise HTTPException(422, "Отметьте хотя бы одно решение")
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS shared_report (solution_id INTEGER PRIMARY KEY)")
        for sid in ids:
            if not conn.execute("SELECT 1 FROM submissions WHERE id=?", (sid,)).fetchone():
                raise HTTPException(404, f"Решение {sid} не найдено")
        conn.executemany("INSERT OR IGNORE INTO shared_report VALUES (?)", ((sid,) for sid in ids))
        return {"received": len(ids), "added": conn.total_changes}


@app.get("/report/shared", summary="Отметки всех проверяющих")
def shared_selection():
    if not DB_PATH.exists():
        return []
    with sqlite3.connect(DB_PATH) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shared_report'").fetchone():
            return []
        return [r[0] for r in conn.execute("""
            SELECT s.id FROM shared_report r JOIN submissions s ON s.id=r.solution_id
            ORDER BY s.contest_id, s.problem_index, s.id
        """)]

@app.get("/report/host-selection", summary="Синхронизация общих отметок")
def host_selection():
    return {"ids": shared_selection(), "can_remove": True}


@app.delete("/report/shared/{solution_id}", summary="Снять общую отметку")
def remove_shared_selection(solution_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='shared_report'").fetchone():
            conn.execute("DELETE FROM shared_report WHERE solution_id=?", (solution_id,))
    return {"ok": True}
