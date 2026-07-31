# logger_config.py
import logging
import os

# Глобальный флаг. Устанавливается из main.py ДО первого вызова get_logger.
# True  — логи идут в файл + консоль (режим --debug)
# False — логи идут только в файл   (дефолтный режим)
_console_enabled: bool = False


def enable_console_logging(enabled: bool = True) -> None:
    """Включить/выключить вывод логов в консоль для всех будущих логгеров."""
    global _console_enabled
    _console_enabled = enabled


def setup_logger(name: str, log_level=logging.DEBUG) -> logging.Logger:
    """
    Создаёт и настраивает логгер для модуля.

    В дебаг-режиме (_console_enabled=True) добавляет StreamHandler.
    В обычном режиме пишет только в файл.
    """
    logger = logging.getLogger(name)
    logger.setLevel(log_level)

    if logger.handlers:
        logger.handlers.clear()

    formatter = logging.Formatter(
        "%(asctime)s - %(name)s - %(levelname)s - %(filename)s:%(lineno)d - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # --- файловый обработчик (всегда) ---
    log_dir = "logs"
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, f"{name.replace('.', '_')}.log")
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # --- консольный обработчик (только в дебаг-режиме) ---
    if _console_enabled:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    # Не пробрасывать записи к root-логгеру, чтобы не дублировать
    logger.propagate = False

    return logger


def get_logger(name: str) -> logging.Logger:
    """Вернуть настроенный логгер. Создаёт его при первом обращении."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        return setup_logger(name)
    return logger
