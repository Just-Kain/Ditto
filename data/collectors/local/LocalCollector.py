
import os
import sqlite3
from pathlib import Path
from core.models import Submission
from core.config import DB_PATH
from utils.file_utils import code_type_definition, use_comments, get_extension
from logger_config import get_logger


class LocalCollector:

    LANG_BY_EXT = {
        'py':  'py',
        'pyw': 'py',
        'cpp': 'c++',
        'cc':  'c++',
        'cxx': 'c++',
        'c':   'c++',
    }

    def __init__(self):
        self.logger = get_logger(__name__)
        self.logger.info("LocalCollector initialization successful")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _lang_from_ext(self, ext: str) -> str | None:
        """Определить язык по расширению файла."""
        return self.LANG_BY_EXT.get(ext.lower())

    def _read_file(self, path: Path) -> str | None:
        for enc in ('utf-8', 'cp1251', 'latin-1'):
            try:
                return path.read_text(encoding=enc)
            except (UnicodeDecodeError, OSError):
                continue
        self.logger.warning(f"Cannot read file: {path}")
        return None

    def _iter_submissions(self, root: Path):
        """
        Генератор (problem_name, user_name, lang, code) для всех файлов в root.
        Поддерживает вложенную (problem-папка) и плоскую структуру.
        """
        subdirs = [p for p in root.iterdir() if p.is_dir()]

        if subdirs:
            # Вложенная структура: root/problem_name/file
            for problem_dir in sorted(subdirs):
                for filepath in sorted(problem_dir.iterdir()):
                    if not filepath.is_file():
                        continue
                    ext = get_extension(str(filepath))
                    lang = self._lang_from_ext(ext)
                    if lang is None:
                        self.logger.warning(f"Unsupported extension '{ext}': {filepath}")
                        continue
                    code = self._read_file(filepath)
                    if code is None:
                        continue
                    yield problem_dir.name, filepath.stem, lang, code
        else:
            # Плоская структура: root/username_problem.ext
            for filepath in sorted(root.iterdir()):
                if not filepath.is_file():
                    continue
                ext = get_extension(str(filepath))
                lang = self._lang_from_ext(ext)
                if lang is None:
                    self.logger.warning(f"Unsupported extension '{ext}': {filepath}")
                    continue
                code = self._read_file(filepath)
                if code is None:
                    continue
                # Пытаемся извлечь problem_name из имени файла (last segment after '_')
                parts = filepath.stem.rsplit('_', 1)
                if len(parts) == 2:
                    user_name, problem_name = parts
                else:
                    user_name, problem_name = filepath.stem, 'default'
                yield problem_name, user_name, lang, code

    # ------------------------------------------------------------------
    # Public API — тот же интерфейс, что у CodeforcesCollector
    # ------------------------------------------------------------------

    def fetch_submissions(self, directory: str, contest_id: int = 0):
        """
        Читает файлы из директории и сохраняет их в SQLite.

        Args:
            directory:  путь к папке с решениями
            contest_id: произвольный ID контеста (для совместимости с моделью)
        """
        root = Path(directory)
        if not root.exists():
            raise FileNotFoundError(f"Directory not found: {directory}")

        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS submissions (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    contest_id   INTEGER NOT NULL,
                    author_id    INTEGER NOT NULL,
                    author_name  TEXT,
                    problem_name TEXT NOT NULL,
                    problem_index TEXT NOT NULL,
                    code         TEXT NOT NULL,
                    language     TEXT NOT NULL,
                    comments     INTEGER,
                    verdict      TEXT NOT NULL,
                    points       INTEGER
                )
            """)

            inserted = 0
            for idx, (problem_name, user_name, lang, code) in enumerate(
                self._iter_submissions(root)
            ):
                comments = use_comments(code, lang)
                cursor.execute("""
                    INSERT INTO submissions
                        (contest_id, author_id, author_name, problem_name,
                         problem_index, code, language, comments, verdict, points)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    contest_id,
                    idx,            # author_id — порядковый номер файла
                    user_name,
                    problem_name,
                    problem_name,   # problem_index = problem_name для локальных данных
                    code,
                    lang,
                    comments,
                    'LOCAL',        # verdict
                    0,
                ))
                inserted += 1

        self.logger.info(f"LocalCollector: loaded {inserted} submissions from '{directory}'")
