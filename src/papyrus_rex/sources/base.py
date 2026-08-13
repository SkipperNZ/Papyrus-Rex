"""Контракт источника (§4): BaseSource ABC + реестр."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import ClassVar

from pydantic import BaseModel

from papyrus_rex.models import RawItem

SOURCE_REGISTRY: dict[str, type[BaseSource]] = {}


class SourceState(BaseModel):
    """Watermark источника в рамках темы (строка source_state)."""

    source_key: str
    last_run_at: datetime | None = None
    cursor: str | None = None


class FetchResult(BaseModel):
    items: list[RawItem]
    cursor: str | None = None
    complete: bool = True
    error: str | None = None


class BaseSource(ABC):
    name: ClassVar[str]

    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg

    @abstractmethod
    async def fetch(self, since: datetime, state: SourceState) -> FetchResult:
        """Вернуть новые RawItem начиная с `since`. Источник не фильтрует по
        релевантности — только по своим query из cfg. Дедуп решает база."""


def register(cls: type[BaseSource]) -> type[BaseSource]:
    SOURCE_REGISTRY[cls.name] = cls
    return cls
