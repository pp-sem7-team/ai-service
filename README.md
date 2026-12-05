# ai-service

## RabbitMQ

Контракт: `RABBITMQ.md` (репозиторий `docs`). Код: `app/broker/`.

- `topology.py` — exchanges, очереди, DLQ (объявляются при старте);
- `handlers.py` — разбор команд, вызов `services/llm.py`, формирование `*.result`, идемпотентность (без pika);
- `rabbit.py` — соединение, потребление, публикация с confirms, ack/nack, переподключение.

Запуск вместе с HTTP: `uvicorn app.main:app` (консьюмер стартует в lifespan, отключается `RABBITMQ_ENABLED=false`).
Только консьюмер: `python -m app.broker`. Настройки — в `.env.example`.

| Ситуация | Действие |
|---|---|
| успех | публикация `done` → ack команды |
| `GenerationError` (в т.ч. невалидная полезная нагрузка) | публикация `failed` → ack |
| битый JSON, нет `message_id` / ID ресурса | nack `requeue=false` (DLQ) |
| неожиданное исключение, результат не принят брокером | nack `requeue=true` (после `x-delivery-limit` — DLQ) |
| повторная доставка той же команды | результат берётся из кэша по `message_id`, LLM не вызывается |
