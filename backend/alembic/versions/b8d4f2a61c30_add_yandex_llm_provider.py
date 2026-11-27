"""Add yandex to llm_provider enum.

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
    # PostgreSQL: ADD VALUE is not transactional on older versions; IF NOT EXISTS
    # keeps re-runs safe. folder_id lives in existing provider_config JSON.
    op.execute("ALTER TYPE llm_provider ADD VALUE IF NOT EXISTS 'yandex'")


def downgrade() -> None:
    # PostgreSQL cannot drop a single enum value safely without recreating the
    # type and rewriting every column that uses it. Leave the value in place;
    # application code simply stops selecting it.
    pass
