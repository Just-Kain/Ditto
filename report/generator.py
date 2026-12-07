"""
ReportGenerator — формирует и отображает отчёт о подозрительных парах.

Консольный вывод использует библиотеку rich.
Методы generate_text() / generate_json() возвращают plain-форматы для сохранения в файл.
"""

import json
import sqlite3
from collections import defaultdict

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.text import Text
from rich import box
from rich.columns import Columns

from data.repositories.contest_groups import load_groups
from core.config import DB_PATH
from logger_config import get_logger

console = Console()


# ---------------------------------------------------------------------------
# URL helpers
# ---------------------------------------------------------------------------

def submission_url(contest_id: int, sub_id: int, group_id: str = "") -> str:
    """
    Формирует ссылку на сабмит Codeforces.

    Без группы: https://codeforces.com/contest/{contest_id}/submission/{sub_id}
    С группой:  https://codeforces.com/group/{group_id}/contest/{contest_id}/submission/{sub_id}
    Локально:   local://submission/{sub_id}
    """
    if not contest_id or sub_id < 0:
        return f"local://submission/{sub_id}"
    if group_id:
        return (
            f"https://codeforces.com/group/{group_id}"
            f"/contest/{contest_id}/submission/{sub_id}"
        )
    return f"https://codeforces.com/contest/{contest_id}/submission/{sub_id}"


# ---------------------------------------------------------------------------
# Score → rich style / progress bar
# ---------------------------------------------------------------------------

def _score_style(score: float) -> str:
    if score >= 0.92:
        return "bold red"
    if score >= 0.80:
        return "bold yellow"
    return "green"


def _score_bar(score: float, width: int = 8) -> str:
    filled = round(score * width)
    return "█" * filled + "░" * (width - filled)


# ---------------------------------------------------------------------------
# ReportGenerator
# ---------------------------------------------------------------------------

class ReportGenerator:

    def __init__(
        self,
        db_path=DB_PATH,
        threshold: float = 0.75,
        group_id: str = "",
        contest_id: str = "",
    ):
        self.db_path    = db_path
        self.threshold  = threshold
        self.groups = {}
        self.group_id   = group_id
        self.contest_id = contest_id
        self.logger     = get_logger(__name__)

    # ------------------------------------------------------------------
    # Data fetching
    # ------------------------------------------------------------------

    def _fetch_candidates(self):
        """
        Возвращает список (sub_id_a, sub_id_b, score) выше порога.

        Исключает:
          - пары одного автора (повторные попытки, не плагиат)
          - пары, где у кого-либо из участников нет имени (организаторы)
        """
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT c.sub_id_a, c.sub_id_b, c.score
                FROM   candidate c
                JOIN   submissions sa ON sa.id = c.sub_id_a
                JOIN   submissions sb ON sb.id = c.sub_id_b
                WHERE  c.score >= ?
                  AND  sa.author_name IS NOT NULL
                  AND  sa.author_name != ''
                  AND  sb.author_name IS NOT NULL
                  AND  sb.author_name != ''
                  AND  sa.author_name != sb.author_name
                ORDER  BY c.score DESC
            """, (self.threshold,))
            return cur.fetchall()

    def _fetch_similarity_details(self, sub_id_a: int, sub_id_b: int):
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT ast_score, diff_score, delta_len
                FROM   similarity_results
                WHERE  sub_id_a = ? AND sub_id_b = ?
                LIMIT  1
            """, (sub_id_a, sub_id_b))
            row = cur.fetchone()
            return row if row else (0.0, 0.0, 0.0)

    def _fetch_submissions_meta(self) -> dict:
        """
        Возвращает {sub_id: (contest_id, author_name, points)}.
        Только записи с непустым именем автора (организаторы исключены).
        """
        with sqlite3.connect(self.db_path) as conn:
            self.groups = load_groups(conn)
            cur = conn.cursor()
            cur.execute("""
                SELECT id, contest_id, author_name, points
                FROM   submissions
                WHERE  author_name IS NOT NULL
                  AND  author_name != ''
            """)
            return {row[0]: (row[1], row[2], row[3]) for row in cur.fetchall()}

    def _fetch_with_comments(self) -> list:
        """Сабмиты с комментариями от именованных участников."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT id, contest_id, author_name, points
                FROM   submissions
                WHERE  comments = 1
                  AND  author_name IS NOT NULL
                  AND  author_name != ''
            """)
            return cur.fetchall()

    def _url(self, contest_id: int, sub_id: int) -> str:
        group = self.groups.get(contest_id, self.group_id if str(contest_id) == str(self.contest_id) else "")
        return submission_url(contest_id, sub_id, group)

    def _rich_cell(self, sub_id: int, author: str, points, contest_id: int) -> str:
        """
        Формирует ячейку таблицы в формате:
            [link=<url>]#<sub_id>[/link]
            <имя>
            <баллы>

        Ссылка кликабельна в терминалах с поддержкой OSC 8.
        """
        url        = self._url(contest_id, sub_id)
        pts_str    = str(int(points)) if points not in (None, "", 0) else "—"
        return (
            f"[link={url}]#{sub_id}[/link]\n"
            f"{author}\n"
            f"[dim]{pts_str} pts[/dim]"
        )

    def _plain_cell(self, sub_id: int, author: str, points) -> str:
        """Текстовая версия ячейки для plain-отчёта."""
        pts_str = str(int(points)) if points not in (None, "", 0) else "—"
        return f"#{sub_id}, {author}, {pts_str}"

    # ------------------------------------------------------------------
    # Rich console output
    # ------------------------------------------------------------------

    def print(self):
        """Вывести rich-отчёт в консоль."""
        candidates    = self._fetch_candidates()
        meta          = self._fetch_submissions_meta()
        with_comments = self._fetch_with_comments()

        self._print_header()

        if not candidates:
            console.print(
                Panel(
                    f"[bold green]Подозрительных пар не обнаружено[/bold green]\n"
                    f"Порог: [cyan]{self.threshold:.0%}[/cyan]",
                    title="Результат",
                    border_style="green",
                )
            )
            self._print_comments_panel(with_comments)
            return

        groups: dict[int, list] = defaultdict(list)
        for sub_a, sub_b, score in candidates:
            groups[sub_a].append((sub_b, score))

        self._print_pairs_table(groups, meta)
        self._print_comments_panel(with_comments)
        self._print_summary(len(candidates), len(with_comments))

    def _print_header(self):
        meta_parts = []
        if self.contest_id:
            meta_parts.append(f"contest [cyan]{self.contest_id}[/cyan]")
        if self.group_id:
            meta_parts.append(f"group [cyan]{self.group_id}[/cyan]")
        meta_parts.append(f"threshold [cyan]{self.threshold:.0%}[/cyan]")

        console.print()
        console.print(
            Panel(
                f"[bold white]Ditto[/bold white] — Code Plagiarism Detector for Codeforces\n"
                f"[dim]{'  ·  '.join(meta_parts)}[/dim]",
                border_style="bright_blue",
                padding=(0, 4),
            )
        )
        console.print()

    def _print_pairs_table(self, groups: dict, meta: dict):
        pair_count = sum(len(v) for v in groups.values())

        table = Table(
            title=(
                f"[bold]Подозрительные пары[/bold]  "
                f"[dim]({pair_count} совпадений)[/dim]"
            ),
            box=box.ROUNDED,
            border_style="bright_blue",
            header_style="bold bright_white on navy_blue",
            show_lines=True,
            expand=True,
        )

        table.add_column("Участник A",  style="bright_cyan", no_wrap=False, ratio=3)
        table.add_column("Участник B",  style="cyan",        no_wrap=False, ratio=3)
        table.add_column("AST",  justify="right", style="white", no_wrap=True, width=6)
        table.add_column("Diff", justify="right", style="white", no_wrap=True, width=6)
        table.add_column("DLen", justify="right", style="white", no_wrap=True, width=6)
        table.add_column("Score", justify="right", no_wrap=True, width=12)

        for root_id, children in groups.items():
            # meta: (contest_id, author_name, points)
            rm = meta.get(root_id, (0, "?", None))
            root_cell = self._rich_cell(root_id, rm[1], rm[2], rm[0])

            first = True
            for child_id, score in children:
                ast_s, diff_s, dlen = self._fetch_similarity_details(root_id, child_id)
                cm = meta.get(child_id, (0, "?", None))
                child_cell = self._rich_cell(child_id, cm[1], cm[2], cm[0])

                style = _score_style(score)
                score_cell = Text()
                score_cell.append(f"{score:.3f}  ", style=style)
                score_cell.append(_score_bar(score), style=style)

                table.add_row(
                    root_cell if first else "",
                    child_cell,
                    f"{ast_s:.3f}",
                    f"{diff_s:.3f}",
                    f"{dlen:.3f}",
                    score_cell,
                )
                first = False

        console.print(table)
        console.print()

    def _print_comments_panel(self, with_comments: list):
        if not with_comments:
            console.print(
                Panel(
                    "[dim]Кодов с комментариями не обнаружено[/dim]",
                    title="Коды с комментариями",
                    border_style="dim",
                )
            )
        else:
            # with_comments: (sub_id, contest_id, author_name, points)
            lines = []
            for sub_id, contest_id, author, points in with_comments:
                lines.append(self._rich_cell(sub_id, author, points, contest_id))
            console.print(
                Panel(
                    "\n\n".join(lines),
                    title=(
                        f"[bold yellow]Коды с комментариями[/bold yellow]  "
                        f"[dim]({len(with_comments)} шт.)[/dim]"
                    ),
                    border_style="yellow",
                )
            )
        console.print()

    def _print_summary(self, pair_count: int, comment_count: int):
        cells = [
            Panel(
                f"[bold red]{pair_count}[/bold red]",
                title="Подозрительных пар",
                border_style="red",
                width=24,
            ),
            Panel(
                f"[bold yellow]{comment_count}[/bold yellow]",
                title="Кодов с комментариями",
                border_style="yellow",
                width=26,
            ),
            Panel(
                f"[bold cyan]{self.threshold:.0%}[/bold cyan]",
                title="Порог",
                border_style="cyan",
                width=12,
            ),
        ]
        console.print(Columns(cells))
        console.print()

    # ------------------------------------------------------------------
    # Plain text (для сохранения в файл)
    # ------------------------------------------------------------------

    def generate_text(self) -> str:
        candidates    = self._fetch_candidates()
        meta          = self._fetch_submissions_meta()
        with_comments = self._fetch_with_comments()

        if not candidates:
            return f"Подозрительных пар не найдено (threshold={self.threshold:.2f}).\n"

        groups: dict[int, list] = defaultdict(list)
        for sub_a, sub_b, score in candidates:
            groups[sub_a].append((sub_b, score))

        W = 36
        header = (
            f"{'Участник A':<{W}}  {'Участник B':<{W}}  "
            f"{'ast':>6}  {'diff':>6}  {'dlen':>6}  {'score':>6}"
        )
        sep   = "-" * len(header)
        lines = ["Совпадение кодов:", sep, header, sep]

        for root_id, children in groups.items():
            rm    = meta.get(root_id, (0, "?", None))
            first = True

            for child_id, score in children:
                ast_s, diff_s, dlen = self._fetch_similarity_details(root_id, child_id)
                cm = meta.get(child_id, (0, "?", None))

                a_col = self._plain_cell(root_id, rm[1], rm[2]) if first else ""
                b_col = self._plain_cell(child_id, cm[1], cm[2])
                first = False

                lines.append(
                    f"{a_col:<{W}}  {b_col:<{W}}  "
                    f"{ast_s:>6.3f}  {diff_s:>6.3f}  {dlen:>6.3f}  {score:>6.3f}"
                )
                if a_col:
                    lines.append(f"  -> {self._url(rm[0], root_id)}")
                lines.append(f"     {self._url(cm[0], child_id)}")

        lines += [sep, ""]

        if with_comments:
            lines.append("Коды с комментариями:")
            for sub_id, cid, author, points in with_comments:
                lines.append(
                    f"  {self._plain_cell(sub_id, author, points)}"
                    f"  {self._url(cid, sub_id)}"
                )
        else:
            lines.append("Кодов с комментариями не обнаружено.")

        lines.append("")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # JSON (для API / фронтенда)
    # ------------------------------------------------------------------

    def generate_json(self) -> str:
        candidates    = self._fetch_candidates()
        meta          = self._fetch_submissions_meta()
        with_comments = self._fetch_with_comments()

        pairs = []
        for sub_a, sub_b, score in candidates:
            ast_s, diff_s, dlen = self._fetch_similarity_details(sub_a, sub_b)
            ma = meta.get(sub_a, (0, "?", None))
            mb = meta.get(sub_b, (0, "?", None))
            pairs.append({
                "sub_id_a":   sub_a,
                "url_a":      self._url(ma[0], sub_a),
                "author_a":   ma[1],
                "points_a":   ma[2],
                "sub_id_b":   sub_b,
                "url_b":      self._url(mb[0], sub_b),
                "author_b":   mb[1],
                "points_b":   mb[2],
                "ast_score":  round(ast_s,  4),
                "diff_score": round(diff_s, 4),
                "delta_len":  round(dlen,   4),
                "score":      round(score,  4),
            })

        comments_out = [
            {
                "sub_id": sid,
                "url":    self._url(cid, sid),
                "author": author,
                "points": points,
            }
            for sid, cid, author, points in with_comments
        ]

        return json.dumps(
            {"threshold": self.threshold, "pairs": pairs, "with_comments": comments_out},
            ensure_ascii=False, indent=2,
        )

    # ------------------------------------------------------------------
    # Save to file
    # ------------------------------------------------------------------

    def save(self, path: str, fmt: str = "txt"):
        """Сохранить отчёт в файл. fmt = 'txt' | 'json'"""
        content = self.generate_text() if fmt == "txt" else self.generate_json()
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        self.logger.info(f"Report saved to {path} (format={fmt})")
        return path
