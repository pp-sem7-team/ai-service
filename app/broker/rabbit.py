"""RabbitMQ-консьюмер AI-сервиса (контракт: RABBITMQ.md).

Схема работы:
- главный поток сессии держит соединение и крутит process_data_events (heartbeat, доставка);
- генерация (до GENERATION_DEADLINE_SECONDS) идёт в пуле потоков, чтобы не блокировать heartbeat;
- результат публикуется и подтверждается (ack/nack) только в главном потоке сессии через
  add_callback_threadsafe: канал pika не потокобезопасен;
- ack исходной команды отправляется после публикации результата, подтверждённой брокером
  (publisher confirms + mandatory); при любой ошибке публикации — nack с requeue=true.
"""
import json
import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Optional

import pika
from pika.exceptions import AMQPError, ChannelError, NackError, UnroutableError

from app import config
from app.broker.handlers import Action, CommandHandler, Generators, Outcome, ResultCache
from app.broker.topology import EXCHANGE_RESULTS, REQUEST_QUEUES, declare_topology

logger = logging.getLogger("ai_service.broker")

APP_ID = "ai-service"


def result_properties(result_key: str, correlation_id: str) -> pika.BasicProperties:
    """AMQP-свойства результата (RABBITMQ.md, «AMQP-свойства»)."""
    return pika.BasicProperties(
        content_type="application/json",
        content_encoding="utf-8",
        delivery_mode=2,
        message_id=str(uuid.uuid4()),
        correlation_id=correlation_id,
        type=result_key,
        timestamp=int(time.time()),
        app_id=APP_ID,
    )


def encode_payload(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def default_generators() -> Generators:
    from app.services import llm  # ленивый импорт: llm создаёт клиент и требует GROQ_API_KEY

    return Generators(
        analyze=llm.analyze_git_diff,
        commit=llm.generate_commit_message,
        pull_request=llm.generate_pull_request,
    )


class _Session:
    """Одно соединение с брокером. После обрыва создаётся заново, старые колбэки становятся no-op."""

    def __init__(self, handler: CommandHandler, stop_event: threading.Event):
        self._handler = handler
        self._stop = stop_event
        self._connection: Optional[pika.BlockingConnection] = None
        self._channel = None
        self._executor: Optional[ThreadPoolExecutor] = None
        self._inflight = 0
        self._lock = threading.Lock()
        self._consumer_tags = []

    # --- подключение ---------------------------------------------------------

    def _connect(self) -> None:
        params = pika.URLParameters(config.RABBITMQ_URL)
        params.heartbeat = config.RABBITMQ_HEARTBEAT_SECONDS
        params.client_properties = {"connection_name": APP_ID}
        self._connection = pika.BlockingConnection(params)
        self._channel = self._connection.channel()
        self._channel.confirm_delivery()  # publisher confirms
        declare_topology(self._channel)
        prefetch = max(1, config.RABBITMQ_PREFETCH)
        self._channel.basic_qos(prefetch_count=prefetch)
        self._executor = ThreadPoolExecutor(
            max_workers=prefetch * len(REQUEST_QUEUES), thread_name_prefix="generation"
        )
        for routing_key, queue in REQUEST_QUEUES.items():
            tag = self._channel.basic_consume(queue=queue, on_message_callback=self._on_message, auto_ack=False)
            self._consumer_tags.append(tag)
        logger.info("connected to RabbitMQ, consuming %s", ", ".join(REQUEST_QUEUES.values()))

    # --- основной цикл -------------------------------------------------------

    def run(self) -> None:
        """Возвращается при штатной остановке, бросает исключение при потере соединения."""
        self._connect()
        try:
            while not self._stop.is_set():
                self._connection.process_data_events(time_limit=1)
            self._drain()
        finally:
            self._close()

    def _drain(self) -> None:
        """Штатная остановка: перестаём брать новые команды и ждём текущие."""
        for tag in self._consumer_tags:
            try:
                self._channel.basic_cancel(tag)
            except AMQPError:
                logger.warning("failed to cancel consumer %s", tag)
        deadline = time.monotonic() + config.RABBITMQ_SHUTDOWN_GRACE_SECONDS
        while self._pending() and time.monotonic() < deadline:
            self._connection.process_data_events(time_limit=0.5)
        if self._pending():
            logger.warning("shutdown: %d command(s) unfinished, broker will redeliver them", self._pending())

    def _pending(self) -> int:
        with self._lock:
            return self._inflight

    def _close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
        try:
            if self._connection is not None and self._connection.is_open:
                self._connection.close()
        except AMQPError:
            pass

    # --- приём команды (главный поток) ---------------------------------------

    def _on_message(self, channel, method, properties, body) -> None:
        with self._lock:
            self._inflight += 1
        try:
            self._executor.submit(
                self._work, method.delivery_tag, method.routing_key, properties.message_id, body
            )
        except RuntimeError:  # пул остановлен
            self._settle(method.delivery_tag, Outcome(Action.RETRY, reason="executor is shut down"))

    # --- генерация (поток пула) ----------------------------------------------

    def _work(self, delivery_tag: int, routing_key: str, message_id: Optional[str], body: bytes) -> None:
        started = time.monotonic()
        try:
            outcome = self._handler.handle(routing_key, message_id, body)
        except Exception as exc:  # handler сам ловит всё, это страховка
            logger.exception("handler crashed on %s %s", routing_key, message_id)
            outcome = Outcome(Action.RETRY, reason=f"{type(exc).__name__}: {exc}")
        logger.info(
            "%s message_id=%s -> %s in %.1fs%s",
            routing_key,
            message_id,
            outcome.action.value,
            time.monotonic() - started,
            f" ({outcome.reason})" if outcome.reason else "",
        )
        try:
            self._connection.add_callback_threadsafe(
                partial(self._settle, delivery_tag, outcome, message_id)
            )
        except AMQPError:
            # Соединение закрыто: брокер сам вернёт неподтверждённую команду в очередь.
            logger.warning("connection closed, command %s will be redelivered", message_id)

    # --- публикация результата и ack/nack (главный поток) --------------------

    def _settle(self, delivery_tag: int, outcome: Outcome, message_id: Optional[str] = None) -> None:
        try:
            if outcome.action is Action.PUBLISH:
                self._channel.basic_publish(
                    exchange=EXCHANGE_RESULTS,
                    routing_key=outcome.result_key,
                    body=encode_payload(outcome.payload),
                    properties=result_properties(outcome.result_key, message_id),
                    mandatory=True,
                )  # в confirm-режиме вернётся только после подтверждения брокером
                self._channel.basic_ack(delivery_tag)
            elif outcome.action is Action.REJECT:
                logger.error("command %s rejected to DLQ: %s", message_id, outcome.reason)
                self._channel.basic_nack(delivery_tag, requeue=False)
            else:
                logger.error("command %s requeued: %s", message_id, outcome.reason)
                self._channel.basic_nack(delivery_tag, requeue=True)
        except (UnroutableError, NackError) as exc:
            # basic.return или basic.nack на публикации: результат не доставлен, команду вернуть в очередь.
            logger.error("result for %s was not accepted by broker (%s), requeueing command", message_id, type(exc).__name__)
            self._nack_requeue(delivery_tag)
        except (AMQPError, ChannelError):
            logger.exception("broker error while settling %s; the broker will redeliver", message_id)
            self._nack_requeue(delivery_tag)
        finally:
            with self._lock:
                self._inflight -= 1

    def _nack_requeue(self, delivery_tag: int) -> None:
        try:
            self._channel.basic_nack(delivery_tag, requeue=True)
        except (AMQPError, ChannelError):
            pass  # канал уже закрыт: нераспознанные сообщения вернутся в очередь автоматически


class RabbitConsumer:
    """Фоновый консьюмер с переподключением."""

    def __init__(self, handler: Optional[CommandHandler] = None):
        self._handler = handler or CommandHandler(
            default_generators(),
            ResultCache(config.RESULT_CACHE_TTL_SECONDS, config.RESULT_CACHE_MAX_ENTRIES),
        )
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> "RabbitConsumer":
        self._thread = threading.Thread(target=self.run_forever, name="rabbit-consumer", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: Optional[float] = None) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout if timeout is not None else config.RABBITMQ_SHUTDOWN_GRACE_SECONDS + 5)

    def run_forever(self) -> None:
        base = config.RABBITMQ_RECONNECT_DELAY_SECONDS
        delay = base
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                _Session(self._handler, self._stop).run()
                return  # штатная остановка
            except (AMQPError, OSError) as exc:
                logger.error("RabbitMQ connection lost: %s: %s", type(exc).__name__, exc)
            except Exception:
                logger.exception("RabbitMQ consumer crashed")
            if time.monotonic() - started > 60:
                delay = base  # соединение прожило долго: сбрасываем backoff
            logger.info("reconnecting in %.0fs", delay)
            self._stop.wait(delay)
            delay = min(delay * 2, base * 16)


def start_rabbit_consumer() -> RabbitConsumer:
    """Запускает консьюмер команд от backend в фоновом потоке."""
    return RabbitConsumer().start()
