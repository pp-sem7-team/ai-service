"""Топология RabbitMQ по RABBITMQ.md (раздел «Топология»).

Объявляется при старте и сервисом, и backend; параметры должны совпадать побайтно.
"""
from typing import Dict, Tuple

EXCHANGE_COMMANDS = "generation.commands"
EXCHANGE_RESULTS = "generation.results"
EXCHANGE_DLX = "generation.dlx"
EXCHANGES = (EXCHANGE_COMMANDS, EXCHANGE_RESULTS, EXCHANGE_DLX)

DELIVERY_LIMIT = 5

# routing key -> имя очереди
REQUEST_QUEUES: Dict[str, str] = {
    "analysis.request": "generation.analysis.requests",
    "commit.request": "generation.commit.requests",
    "pull_request.request": "generation.pull_request.requests",
}
RESULT_QUEUES: Dict[str, str] = {
    "analysis.result": "generation.analysis.results",
    "commit.result": "generation.commit.results",
    "pull_request.result": "generation.pull_request.results",
}


def dlq_name(queue: str) -> str:
    return f"{queue}.dlq"


def queue_arguments(queue: str) -> dict:
    return {
        "x-queue-type": "quorum",
        "x-dead-letter-exchange": EXCHANGE_DLX,
        "x-dead-letter-routing-key": dlq_name(queue),
        "x-delivery-limit": DELIVERY_LIMIT,
    }


def _bindings() -> Tuple[Tuple[str, str, str], ...]:
    """(exchange, routing_key, queue) для рабочих очередей."""
    return tuple(
        [(EXCHANGE_COMMANDS, rk, q) for rk, q in REQUEST_QUEUES.items()]
        + [(EXCHANGE_RESULTS, rk, q) for rk, q in RESULT_QUEUES.items()]
    )


def declare_topology(channel) -> None:
    """Идемпотентно объявляет exchanges, очереди, DLQ и привязки."""
    for exchange in EXCHANGES:
        channel.exchange_declare(exchange=exchange, exchange_type="direct", durable=True)

    for exchange, routing_key, queue in _bindings():
        dlq = dlq_name(queue)
        # DLQ: durable quorum, без dead-letter параметров и delivery-limit.
        channel.queue_declare(queue=dlq, durable=True, arguments={"x-queue-type": "quorum"})
        channel.queue_bind(queue=dlq, exchange=EXCHANGE_DLX, routing_key=dlq)

        channel.queue_declare(queue=queue, durable=True, arguments=queue_arguments(queue))
        channel.queue_bind(queue=queue, exchange=exchange, routing_key=routing_key)
