FROM python:3.13-slim

# Системные зависимости для libclang (C++ анализ)
RUN apt-get update && apt-get install -y \
    libclang-dev \
    clang \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Зависимости Python
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir fastapi uvicorn[standard]

# Исходники
COPY . .

# Папка для логов и БД
RUN mkdir -p logs data/storage

# Переменные окружения (перекрываются через docker-compose / -e)
ENV CF_KEY=""
ENV CF_SECRET=""
ENV CLANG_PATH="/usr/lib/llvm-14/lib/libclang.so.1"
ENV CLANG_INCLUDE_LLVM="/usr/lib/llvm-14/lib/clang/14/include"
ENV CLANG_INCLUDE_GCC=""
ENV CLANG_INCLUDE_GCC_ARCH=""
ENV CLANG_INCLUDE_GCC_MINGW=""

EXPOSE 8000

CMD ["uvicorn", "api.app:app", "--host", "0.0.0.0", "--port", "8000"]
