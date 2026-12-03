"""Запуск только консьюмера (без HTTP): python -m app.broker"""
import logging
import signal
import threading

from app.broker.rabbit import RabbitConsumer

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

consumer = RabbitConsumer()
stop = threading.Event()
for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, lambda *_: stop.set())
consumer.start()
stop.wait()
consumer.stop()
