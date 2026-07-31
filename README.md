# Ditto — Code Plagiarism Detector for Codeforces

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License](https://img.shields.io/badge/license-Apache%202.0-green)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688)
![Docker](https://img.shields.io/badge/docker-ready-2496ED)

Локальная система автоматического обнаружения плагиата среди решений задач в контестах Codeforces. Загружает посылки через CF API, строит AST-деревья кода, попарно сравнивает решения и выдаёт ранжированный отчёт с кликабельными ссылками на сабмиты.

---

## Как это работает

```
Codeforces API  или  локальная директория
        │
        ▼
CodeforcesCollector / LocalCollector
        │   скачивает решения, сохраняет в SQLite
        ▼
ASTEncoder             — строит AST (Python: ast, C++: libclang)
        │
        ▼
FeatureExtractor       — упаковывает код + AST в FeatureVector
        │
        ▼
SimilarityEngine       — попарное сравнение (multiprocessing)
        │
        ▼
Ranker                 — взвешенная агрегация метрик → кандидаты
        │
        ▼
ReportGenerator        — отчёт в консоли / txt / JSON
```

---

## Метрики схожести

| Метрика | Что измеряет | Вес |
|---|---|---|
| `ast_score` | Схожесть строкового представления AST (`SequenceMatcher`) | 0.80 |
| `diff_score` | Схожесть исходного текста (построчный diff) | 0.15 |
| `delta_len` | Нормированная разница длин кода | 0.05 |

Итоговый `score = ast_score × 0.80 + diff_score × 0.15 + delta_len × 0.05`.

Пары с одинаковым автором (повторные попытки) и пары с пустым именем (организаторы) исключаются автоматически.

---

## Структура проекта

```
aid/
├── main.py                        # Точка входа: --contest / --local / --api
├── logger_config.py               # Фабрика логгеров (файл + консоль в --debug)
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
├── .env.example                   # Шаблон переменных окружения
│
├── core/
│   ├── config.py                  # Настройки: пути, CF-ключи, список языков
│   ├── models.py                  # Dataclasses: Submission, FeatureVector, …
│   ├── pipeline.py                # Оркестратор шагов
│   └── logging_config.json
│
├── data/
│   ├── collectors/
│   │   ├── codeforces/
│   │   │   ├── CodeforcesRequest.py   # HTTP-клиент CF API (HMAC SHA-512)
│   │   │   └── CodeforcesCollector.py
│   │   └── local/
│   │       └── LocalCollector.py      # Анализ локальной директории
│   ├── repositories/
│   │   ├── result_repository.py
│   │   └── candidate_repository.py
│   └── storage/                   # SQLite БД (генерируется при запуске)
│
├── parsing/
│   ├── encoder.py                 # Читает из БД, запускает парсер
│   └── ast/
│       ├── ast_encoder_interface.py   # ABC для парсеров
│       ├── py_to_ast_encoder.py       # Python → ZSSNode (stdlib ast)
│       └── cpp_to_ast_encoder.py      # C++ → ZSSNode (libclang)
│
├── features/
│   └── extractor.py
├── similarity/
│   └── engine.py                  # Pool-параллельное попарное сравнение
├── ranking/
│   └── scorer.py                  # numpy-взвешенная агрегация
├── report/
│   └── generator.py               # rich-консоль + plain-text + JSON
├── api/
│   └── app.py                     # FastAPI REST API
└── utils/
    └── file_utils.py
```

---

## Установка

**Требования:**
- Python 3.10+
- LLVM / libclang — только для анализа C++ ([скачать LLVM](https://releases.llvm.org/))

```bash
git clone https://github.com/<user>/Ditto.git
cd Ditto
pip install -r requirements.txt
cp .env.example .env   # заполните ключи
```

---

## Настройка (.env)

```env
# Codeforces API — получить на https://codeforces.com/settings/api
CF_KEY=ваш_ключ
CF_SECRET=ваш_секрет

# Путь к libclang (только для C++)
# Windows: C:\Program Files\LLVM\bin\libclang.dll
# Linux:   /usr/lib/llvm-14/lib/libclang.so
CLANG_PATH=C:\Program Files\LLVM\bin\libclang.dll

# Пути к системным include (только для C++)
CLANG_INCLUDE_LLVM=C:\Program Files\LLVM\lib\clang\19\include
CLANG_INCLUDE_GCC=C:\MinGW\include\c++\13.2.0
```

По умолчанию анализируется только Python. Для включения C++ используйте `PUT /languages` или переменную `INCLUDING_LANGUAGE` в `core/config.py`.

---

## Запуск

### CLI — Codeforces API

```bash
# Публичный контест:
python main.py --contest 657023

# Групповой контест (требует CF_KEY / CF_SECRET):
python main.py --contest 657023 --group b4hWjnSy2p

# Изменить порог схожести (по умолчанию 0.75):
python main.py --contest 657023 --group b4hWjnSy2p --threshold 0.85

# Режим отладки (логи в консоль):
python main.py --contest 657023 --debug
```

### CLI — Локальные файлы

```bash
python main.py --local ./solutions
```

LocalCollector поддерживает два формата директорий:

**Вложенная (по задачам):**
```
solutions/
    A/
        alice.py
        bob.cpp
    B/
        carol.py
```

**Плоская (`username_задача.расширение`):**
```
solutions/
    alice_A.py
    bob_A.cpp
    carol_B.py
```

### REST API

```bash
python main.py --api --port 8000
# Документация: http://localhost:8000/docs
```

| Метод | Путь | Описание |
|---|---|---|
| `PUT` | `/login` | CF_KEY и CF_SECRET |
| `PUT` | `/contest` | contestId + groupId |
| `PUT` | `/languages` | Анализируемые языки (`py`, `c++`) |
| `PUT` | `/threshold` | Порог score (0.0–1.0) |
| `GET` | `/start` | Запустить pipeline в фоне |
| `GET` | `/status` | Состояние pipeline |
| `GET` | `/log` | Последние строки лога |
| `GET` | `/report/text` | Текстовый отчёт |
| `GET` | `/report/json` | JSON-отчёт |
| `POST` | `/solution` | Инкрементальная проверка нового решения |

### Docker

```bash
cp .env.example .env   # заполните ключи
docker-compose up -d
# Документация: http://localhost:8000/docs
```

---

## Вывод

Консольный отчёт строится через `rich`. Каждая запись содержит кликабельную ссылку на сабмит (поддерживается в терминалах с OSC 8), имя участника и его баллы. Score окрашивается:

- 🔴 `≥ 0.92` — высокая вероятность копирования
- 🟡 `≥ 0.80` — подозрительно
- 🟢 `< 0.80` — пограничный случай (выше порога)

Дополнительно выводятся посылки с комментариями — нетипичными для соревновательного кода.

---

## База данных (SQLite)

Файл `data/storage/aid.db` создаётся автоматически.

| Таблица | Что хранит |
|---|---|
| `submissions` | Метаданные и код всех посылок |
| `similarity_results` | Попарные значения ast_score / diff_score / delta_len |
| `candidate` | Финальные подозрительные пары с итоговым score |

---

## ⚠️ Безопасность

- **Никогда** не коммитьте `.env` — в нём хранятся ключи API.
- Используйте `.env.example` как шаблон.
- CF API ключи можно отозвать на странице [https://codeforces.com/settings/api](https://codeforces.com/settings/api).

---

## Лицензия

[Apache License 2.0](LICENSE)
