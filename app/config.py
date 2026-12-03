import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
if not GROQ_API_KEY:
    raise ValueError(
        f"Переменная GROQ_API_KEY не найдена в .env по пути: {BASE_DIR / '.env'}"
    )

# Используемая модель Groq API
MODEL_NAME = os.environ.get("MODEL_NAME", "qwen/qwen3.8-27b").strip()

# --- Таймауты и повторы -------------------------------------------------------
# Общий дедлайн на одну генерацию (включая повторы и паузы) должен быть заметно меньше
# таймаута backend (по умолчанию 5 минут), иначе backend переведёт ресурс в failed раньше.
LLM_TIMEOUT_SECONDS = _float("LLM_TIMEOUT_SECONDS", 60)  # одна попытка
LLM_MAX_RETRIES = _int("LLM_MAX_RETRIES", 2)  # доп. попытки (всего +1)
GENERATION_DEADLINE_SECONDS = _float("GENERATION_DEADLINE_SECONDS", 240)
RETRY_BACKOFF_SECONDS = _float(
    "RETRY_BACKOFF_SECONDS", 2
)  # 2, 4, 8, ... если нет retry-after

# --- Лимиты токенов (по умолчанию — бесплатный тариф Groq: ITPM 7000, OTPM 1000) -----
MAX_INPUT_TOKENS = _int("MAX_INPUT_TOKENS", 6000)  # запас под ITPM 7000
PROMPT_OVERHEAD_TOKENS = _int(
    "PROMPT_OVERHEAD_TOKENS", 800
)  # системный промпт (~700 измерено)
BYTES_PER_TOKEN = _float("BYTES_PER_TOKEN", 2.4)  # консервативная оценка для кода

MAX_OUTPUT_TOKENS_ANALYSIS = _int("MAX_OUTPUT_TOKENS_ANALYSIS", 900)
MAX_OUTPUT_TOKENS_COMMIT = _int("MAX_OUTPUT_TOKENS_COMMIT", 150)
MAX_OUTPUT_TOKENS_PR = _int("MAX_OUTPUT_TOKENS_PR", 600)

# none | low | medium | high. Пусто — параметр не отправляется (поведение модели по умолчанию).
REASONING_EFFORT = os.environ.get("REASONING_EFFORT", "").strip()

# Проверка, что entity_name реально встречается в raw_diff (защита от галлюцинаций):
# off — не проверять, warn — писать предупреждение в лог, strict — считать ответ невалидным (повтор -> failed).
VERIFY_ENTITY_NAMES = os.environ.get("VERIFY_ENTITY_NAMES", "warn").strip().lower()
if VERIFY_ENTITY_NAMES not in {"off", "warn", "strict"}:
    raise ValueError("VERIFY_ENTITY_NAMES must be one of: off, warn, strict")

# --- RabbitMQ -----------------------------------------------------------------
# Транспорт и контракт описаны в RABBITMQ.md. Параметры топологии (имена exchanges/очередей,
# x-delivery-limit) в конфигурацию намеренно не вынесены: они фиксированы контрактом и должны
# совпадать с объявлением на стороне backend, иначе брокер ответит PRECONDITION_FAILED.
RABBITMQ_ENABLED = os.environ.get("RABBITMQ_ENABLED", "true").strip().lower() not in {"0", "false", "no", "off"}
RABBITMQ_URL = os.environ.get("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/%2F").strip()
RABBITMQ_PREFETCH = _int("RABBITMQ_PREFETCH", 1)  # на каждую очередь команд
RABBITMQ_HEARTBEAT_SECONDS = _int("RABBITMQ_HEARTBEAT_SECONDS", 60)
RABBITMQ_RECONNECT_DELAY_SECONDS = _float("RABBITMQ_RECONNECT_DELAY_SECONDS", 2)  # растёт до x16
RABBITMQ_SHUTDOWN_GRACE_SECONDS = _float("RABBITMQ_SHUTDOWN_GRACE_SECONDS", 30)
# Кэш результатов по message_id команды: повторная доставка не вызывает LLM второй раз.
RESULT_CACHE_TTL_SECONDS = _float("RESULT_CACHE_TTL_SECONDS", 3600)
RESULT_CACHE_MAX_ENTRIES = _int("RESULT_CACHE_MAX_ENTRIES", 1000)
