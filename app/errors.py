"""Ожидаемые ошибки генерации.

Соответствуют GenerationError из RABBITMQ.md: сервис публикует результат со
status: failed и error = {code, message}, затем делает ack. Любое другое исключение
считается неожиданным сбоем: консьюмер должен сделать nack с requeue=true.
"""

PROVIDER_UNAVAILABLE = "provider_unavailable"
INVALID_PROVIDER_RESPONSE = "invalid_provider_response"
INTERNAL_ERROR = "internal_error"


class GenerationError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"
