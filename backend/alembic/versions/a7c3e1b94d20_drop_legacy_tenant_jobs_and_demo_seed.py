"""Удалить legacy tenant, index jobs, demo seed и копии эмбеддингов у агентов.

Revision ID: a7c3e1b94d20
Revises: 56b798dac315
Create Date: 2026-11-27

Downgrade пересоздаёт таблицы и колонки, но не восстанавливает удалённые строки.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7c3e1b94d20"
down_revision: Union[str, None] = "56b798dac315"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    dangling = bind.execute(
        sa.text(
            """
            SELECT COUNT(*) FROM agents a
            LEFT JOIN knowledge_bases k ON k.id = a.kb_id
            WHERE a.kb_id IS NOT NULL AND k.id IS NULL
            """
        )
    ).scalar()
    if dangling:
        raise RuntimeError(
            f"{dangling} agents.kb_id values point at a missing knowledge base. "
            "Fix those rows before adding the foreign key. This migration does not delete them."
        )

    op.drop_index("ix_knowledge_bases_tenant_id", table_name="knowledge_bases")
    op.drop_constraint("knowledge_bases_tenant_id_fkey", "knowledge_bases", type_="foreignkey")
    op.drop_column("knowledge_bases", "tenant_id")

    op.drop_index("ix_kb_documents_tenant_id", table_name="kb_documents")
    op.drop_constraint("kb_documents_tenant_id_fkey", "kb_documents", type_="foreignkey")
    op.drop_column("kb_documents", "tenant_id")

    op.drop_index("ix_kb_chunks_tenant_id", table_name="kb_chunks")
    op.drop_constraint("kb_chunks_tenant_id_fkey", "kb_chunks", type_="foreignkey")
    op.drop_column("kb_chunks", "tenant_id")

    op.drop_table("tenants")
    op.drop_table("index_jobs")
    op.drop_table("knowledge_files")

    op.drop_column("workspaces", "example_seed_state")
    op.drop_column("agents", "jina_api_key")
    op.drop_column("agents", "siliconflow_api_key")
    op.drop_column("agents", "embedding_provider")
    op.drop_column("agents", "embedding_api_base")
    op.drop_column("agents", "embedding_model")
    op.drop_column("agents", "embedding_batch_size")
    op.drop_column("agents", "kb_setup_completed")

    op.create_foreign_key(
        "agents_kb_id_fkey",
        "agents",
        "knowledge_bases",
        ["kb_id"],
        ["id"],
        ondelete="SET NULL",
    )

    for type_name in ("file_status", "job_status", "job_type"):
        op.execute(f"DROP TYPE IF EXISTS {type_name}")


def downgrade() -> None:
    op.drop_constraint("agents_kb_id_fkey", "agents", type_="foreignkey")

    op.add_column("agents", sa.Column("kb_setup_completed", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("agents", sa.Column("embedding_batch_size", sa.Integer(), nullable=False, server_default="4"))
    op.add_column("agents", sa.Column("embedding_model", sa.String(length=100), nullable=False, server_default="jina-embeddings-v3"))
    op.add_column("agents", sa.Column("embedding_api_base", sa.String(length=500), nullable=True))
    op.add_column("agents", sa.Column("embedding_provider", sa.String(length=20), nullable=False, server_default="jina"))
    op.add_column("agents", sa.Column("siliconflow_api_key", sa.String(length=500), nullable=True))
    op.add_column("agents", sa.Column("jina_api_key", sa.String(length=500), nullable=True))
    op.add_column(
        "workspaces",
        sa.Column("example_seed_state", sa.String(length=20), nullable=False, server_default="pending"),
    )

    op.create_table(
        "tenants",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("slug", sa.String(length=50), nullable=False),
        sa.Column("plan", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tenants_slug", "tenants", ["slug"], unique=True)

    for table in ("knowledge_bases", "kb_documents", "kb_chunks"):
        op.add_column(table, sa.Column("tenant_id", sa.String(length=36), nullable=True))
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"], unique=False)
        op.create_foreign_key(f"{table}_tenant_id_fkey", table, "tenants", ["tenant_id"], ["id"])

    job_type = sa.Enum("full", "incremental", "url_refetch", name="job_type")
    job_status = sa.Enum("queued", "running", "completed", "failed", name="job_status")
    file_status = sa.Enum("uploading", "processing", "ready", "failed", "pending", name="file_status")

    op.create_table(
        "index_jobs",
        sa.Column("id", sa.String(length=50), nullable=False),
        sa.Column("agent_id", sa.String(length=50), nullable=False),
        sa.Column("job_type", job_type, nullable=False),
        sa.Column("status", job_status, nullable=True),
        sa.Column("params", sa.JSON(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_index_jobs_agent_id", "index_jobs", ["agent_id"], unique=False)
    op.create_index("ix_index_jobs_status", "index_jobs", ["status"], unique=False)
    op.create_index("ix_jobs_agent_status", "index_jobs", ["agent_id", "status"], unique=False)
    op.create_index("ix_jobs_created", "index_jobs", ["created_at"], unique=False)

    op.create_table(
        "knowledge_files",
        sa.Column("id", sa.String(length=50), nullable=False),
        sa.Column("agent_id", sa.String(length=50), nullable=False),
        sa.Column("filename", sa.String(length=500), nullable=False),
        sa.Column("file_size", sa.Integer(), nullable=True),
        sa.Column("file_type", sa.String(length=50), nullable=True),
        sa.Column("status", file_status, nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_knowledge_files_agent", "knowledge_files", ["agent_id"], unique=False)
    op.create_index("ix_knowledge_files_agent_id", "knowledge_files", ["agent_id"], unique=False)
    op.create_index("ix_knowledge_files_status", "knowledge_files", ["status"], unique=False)
