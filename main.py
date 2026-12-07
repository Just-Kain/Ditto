"""
Ditto — Code Plagiarism Detector for Codeforces

Режимы запуска:

    # Полный pipeline через CF API:
    python main.py --contest 657023 --group b4hWjnSy2p

    # Pipeline на локальных файлах:
    python main.py --local ./solutions

    # REST API-сервер:
    python main.py --api

    # API на другом порту:
    python main.py --api --port 9000

    # Изменить порог схожести (по умолчанию 0.75):
    python main.py --contest 657023 --group b4hWjnSy2p --threshold 0.8

    # Дебаг: логи пишутся и в консоль, и в файл:
    python main.py --contest 657023 --group b4hWjnSy2p --debug
"""

import argparse
import logging
import logging.config
import json
import os

import logger_config  # импортируем модуль, чтобы вызвать enable_console_logging до get_logger

from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    Progress, SpinnerColumn, TextColumn,
    BarColumn, TimeElapsedColumn, MofNCompleteColumn,
)
from rich import box
from rich.table import Table
from rich.rule import Rule

console = Console()


# ---------------------------------------------------------------------------
# Logging init
# ---------------------------------------------------------------------------

def init_logging(debug: bool = False) -> None:
    """
    Настройка логирования.
    debug=True  — логи идут в файл + в консоль (уровень DEBUG).
    debug=False — логи идут только в файл (уровень INFO), консоль чистая.
    """
    logger_config.enable_console_logging(debug)

    os.makedirs("logs", exist_ok=True)

    # Настраиваем root-логгер: только файл в любом режиме.
    # Модульные логгеры (get_logger) добавят консоль сами, если debug=True.
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if debug else logging.INFO)

    if not root.handlers:
        file_handler = logging.FileHandler("logs/app.log", encoding="utf-8")
        file_handler.setFormatter(logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        ))
        root.addHandler(file_handler)


# ---------------------------------------------------------------------------
# Rich helpers
# ---------------------------------------------------------------------------

def print_banner() -> None:
    console.print()
    console.print(
        Panel.fit(
            "[bold bright_blue]Ditto[/bold bright_blue]"
            " [white]— Code Plagiarism Detector for Codeforces[/white]",
            border_style="bright_blue",
            padding=(0, 6),
        )
    )
    console.print()


def print_config_table(params: dict) -> None:
    t = Table(box=box.SIMPLE, show_header=False, padding=(0, 2))
    t.add_column(style="dim")
    t.add_column(style="cyan")
    for k, v in params.items():
        if v:
            t.add_row(k, str(v))
    console.print(t)
    console.print()


def make_progress() -> Progress:
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description:<36}"),
        BarColumn(bar_width=28),
        MofNCompleteColumn(),
        TextColumn(" "),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    )


def key_step(msg: str) -> None:
    """Печатает ключевой момент pipeline без лишнего шума."""
    console.print(f"  [dim]>[/dim] {msg}")


# ---------------------------------------------------------------------------
# Pipeline step functions
# ---------------------------------------------------------------------------

_dirty_features = None
_features       = None
_results        = None


def _run_ast(pipeline):
    import pickle
    global _dirty_features
    _dirty_features = pipeline.ast_parser.encode()
    with open("stage_save.pkl", "wb") as f:
        pickle.dump(_dirty_features, f)


def _run_features(pipeline):
    global _features
    _features = pipeline.feature_extractor.extract(_dirty_features)


def _run_similarity(pipeline):
    global _results
    _results = pipeline.engine.extract(_features)
    pipeline.result_repo.save_many(_results)


def _run_ranking(pipeline):
    candidates = pipeline.ranker.rate(_results)
    pipeline.rank_repo.save_many(candidates)


# ---------------------------------------------------------------------------
# Pipeline runners
# ---------------------------------------------------------------------------

def run_pipeline(contest_id: str, group_id: str, threshold: float) -> None:
    from core.pipeline import Pipeline

    print_banner()
    print_config_table({
        "Режим":      "Codeforces API",
        "Contest ID": contest_id,
        "Group ID":   group_id or "—",
        "Threshold":  f"{threshold:.0%}",
    })

    pipeline = Pipeline(threshold=threshold)

    steps = [
        ("Загрузка решений с Codeforces",
            lambda: pipeline.collector.fetch_submissions(contest_id, group_id)),
        ("Построение AST-деревьев",
            lambda: _run_ast(pipeline)),
        ("Извлечение признаков",
            lambda: _run_features(pipeline)),
        ("Попарное сравнение решений",
            lambda: _run_similarity(pipeline)),
        ("Ранжирование",
            lambda: _run_ranking(pipeline)),
    ]

    with make_progress() as progress:
        task = progress.add_task("Инициализация...", total=len(steps))
        for label, fn in steps:
            progress.update(task, description=label)
            fn()
            progress.advance(task)
        progress.update(task, description="Готово")

    console.print()
    console.print(Rule("[dim]Отчёт[/dim]"))
    console.print()

    pipeline.report_generator.contest_id = contest_id
    pipeline.report_generator.group_id   = group_id
    pipeline.report_generator.print()


def run_local(directory: str, threshold: float) -> None:
    from core.pipeline import Pipeline
    from data.collectors.local.LocalCollector import LocalCollector

    print_banner()
    print_config_table({
        "Режим":      "Локальные файлы",
        "Директория": directory,
        "Threshold":  f"{threshold:.0%}",
    })

    pipeline        = Pipeline(threshold=threshold)
    local_collector = LocalCollector()

    steps = [
        ("Загрузка локальных решений",
            lambda: local_collector.fetch_submissions(directory)),
        ("Построение AST-деревьев",
            lambda: _run_ast(pipeline)),
        ("Извлечение признаков",
            lambda: _run_features(pipeline)),
        ("Попарное сравнение решений",
            lambda: _run_similarity(pipeline)),
        ("Ранжирование",
            lambda: _run_ranking(pipeline)),
    ]

    with make_progress() as progress:
        task = progress.add_task("Инициализация...", total=len(steps))
        for label, fn in steps:
            progress.update(task, description=label)
            fn()
            progress.advance(task)
        progress.update(task, description="Готово")

    console.print()
    console.print(Rule("[dim]Отчёт[/dim]"))
    console.print()

    pipeline.report_generator.print()


def run_api(host: str = "0.0.0.0", port: int = 8000) -> None:
    try:
        import uvicorn
    except ImportError:
        console.print(
            "[bold red]uvicorn не установлен.[/bold red] "
            "Установите: [cyan]pip install uvicorn\\[standard] fastapi[/cyan]"
        )
        return

    print_banner()
    console.print(
        Panel(
            f"[bold green]REST API запущен[/bold green]\n"
            f"Адрес:        [cyan]http://{host}:{port}[/cyan]\n"
            f"Проверка файлов: [cyan]http://localhost:{port}/[/cyan]\n"
            f"Документация: [cyan]http://localhost:{port}/docs[/cyan]",
            border_style="green",
            title="API Server",
        )
    )
    console.print()
    uvicorn.run("api.app:app", host=host, port=port, reload=False)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Ditto — Code Plagiarism Detector for Codeforces",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--contest", metavar="CONTEST_ID",
                      help="ID контеста на Codeforces (запуск через CF API)")
    mode.add_argument("--local",   metavar="DIR",
                      help="Путь к локальной директории с решениями")
    mode.add_argument("--api",     action="store_true",
                      help="Запустить REST API-сервер")

    parser.add_argument("--group",     metavar="GROUP_ID", default="",
                        help="Код группы Codeforces (нужен при --contest)")
    parser.add_argument("--threshold", type=float, default=0.75,
                        help="Пороговый score для отчёта (default: 0.75)")
    parser.add_argument("--host",      default="0.0.0.0",
                        help="Хост API-сервера (default: 0.0.0.0)")
    parser.add_argument("--port",      type=int, default=8000,
                        help="Порт API-сервера (default: 8000)")
    parser.add_argument("--debug",     action="store_true",
                        help="Показывать логи в консоли (дебаг-режим)")

    args = parser.parse_args()

    # Логирование должно быть настроено ДО импорта любых модулей проекта
    init_logging(debug=args.debug)

    if args.debug:
        console.print("[dim]Дебаг-режим включён: логи пишутся в консоль и в файл.[/dim]")
        console.print()

    if args.api:
        run_api(host=args.host, port=args.port)
    elif args.contest:
        run_pipeline(
            contest_id=args.contest,
            group_id=args.group,
            threshold=args.threshold,
        )
    elif args.local:
        run_local(directory=args.local, threshold=args.threshold)
