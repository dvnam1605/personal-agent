"""Entity storage abstractions and in-memory implementation (spec P17-01)."""

from __future__ import annotations

from typing import Protocol

from app.domain.enums import EntityType
from app.domain.models.context.entity import EntityRecord


class EntityStore(Protocol):
    """Protocol for entity record persistence."""

    async def save_entity(self, entity: EntityRecord) -> EntityRecord:
        """Persist or update an entity record."""
        ...

    async def list_entities(
        self, user_id: str, entity_type: EntityType | None = None
    ) -> list[EntityRecord]:
        """List entities for a user, optionally filtered by entity type."""
        ...


class InMemoryEntityStore:
    """In-memory entity store for single-process testing and development (PostgreSQL/pgvector persistence planned for P18)."""

    def __init__(self) -> None:
        self._entities: dict[str, EntityRecord] = {}

    async def save_entity(self, entity: EntityRecord) -> EntityRecord:
        self._entities[entity.id] = entity
        return entity

    async def list_entities(
        self, user_id: str, entity_type: EntityType | None = None
    ) -> list[EntityRecord]:
        results: list[EntityRecord] = []
        for e in self._entities.values():
            if e.user_id == user_id:
                if entity_type is None or e.entity_type == entity_type:
                    results.append(e)
        return results
