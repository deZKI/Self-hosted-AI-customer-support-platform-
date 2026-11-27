"""Добавить yandex в enum llm_provider.

Revision ID: b8d4f2a61c30
Revises: a7c3e1b94d20
Create Date: 2026-11-27
"""

from typing import Sequence, Union

from alembic import op

revision: str = "b8d4f2a61c30"
down_revision: Union[str, None] = "a7c3e1b94d20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # PostgreSQL: на старых версиях ADD VALUE не транзакционен; IF NOT EXISTS
    # безопасен при повторном прогоне. folder_id лежит в существующем JSON provider_config.
    op.execute("ALTER TYPE llm_provider ADD VALUE IF NOT EXISTS 'yandex'")


def downgrade() -> None:
    # PostgreSQL нельзя безопасно убрать одно значение enum без пересоздания типа
    # и переписывания всех колонок. Оставляем значение; код приложения просто
    # перестаёт его выбирать.
    pass
