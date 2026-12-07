import sqlite3
from core.config import DB_PATH

class SimilarityCandidateRepository:
    def __init__(self, db_path=DB_PATH):
        self.db_path = db_path

    def _ensure_table(self, cursor):
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS candidate (
                sub_id_a INTEGER,
                sub_id_b INTEGER,
                score    REAL
            )
        """)

    def clear(self):
        """Очистить таблицу перед новым запуском."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            self._ensure_table(cursor)
            cursor.execute("DELETE FROM candidate")

    def save_many(self, candidates):
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            self._ensure_table(cursor)
            cursor.execute("DELETE FROM candidate")  # идемпотентность
            self.append(cursor, candidates)

    def append(self, cursor, candidates):
        self._ensure_table(cursor)
        cursor.executemany("""
            INSERT INTO candidate (sub_id_a, sub_id_b, score)
            VALUES (?, ?, ?)
        """, [
            (c.subID_a, c.subID_b, c.score)
            for c in candidates
        ])

    def fetch_all(self, threshold: float = 0.0):
        """Вернуть всех кандидатов выше порога, отсортированных по score убыванию."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()
            self._ensure_table(cursor)
            cursor.execute(
                "SELECT sub_id_a, sub_id_b, score FROM candidate WHERE score >= ? ORDER BY score DESC",
                (threshold,)
            )
            return cursor.fetchall()
