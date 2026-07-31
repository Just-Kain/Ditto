from pathlib import Path
import os
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")

DB_PATH = BASE_DIR / "data" / "storage" / "aid.db"
LOG_DIR = BASE_DIR / "logs"
LOG_CONFIG = BASE_DIR / "core" / "logging_config.json"

CF_KEY    = os.getenv("CF_KEY", "")
CF_SECRET = os.getenv("CF_SECRET", "")

CLANG_PATH = os.getenv("CLANG_PATH", r"C:\Program Files\LLVM\bin\libclang.dll")

CLANG_INCLUDES = [
    os.getenv("CLANG_INCLUDE_LLVM",    r"C:\Program Files\LLVM\lib\clang\19\include"),
    os.getenv("CLANG_INCLUDE_GCC",     r"C:\MinGW\include\c++\13.2.0"),
    os.getenv("CLANG_INCLUDE_GCC_ARCH",r"C:\MinGW\include\c++\13.2.0\x86_64-w64-mingw32"),
    os.getenv("CLANG_INCLUDE_GCC_MINGW",r"C:\MinGW\lib\gcc\mingw32\6.3.0\include\c++\mingw32"),
]

# Now supported languages: python as "py", c++ compiler with clang as "c++"
INCLUDING_LANGUAGE = ('py',)
