"""Documents and daily spend."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.create_table(
        "document",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("sha256", sa.String(64), nullable=False, unique=True),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("media_type", sa.String(50), nullable=False),
        sa.Column("size_bytes", sa.Integer, nullable=False),
        sa.Column("pages", sa.Integer, nullable=False),
        sa.Column("is_scan", sa.Boolean, nullable=False),
        sa.Column("has_facturx", sa.Boolean, nullable=False),
        sa.Column("uploaded_by", sa.String(200), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(1000)),
        sa.Column("method", sa.String(30)),
        sa.Column("invoice_json", sa.Text),
        sa.Column("issues_json", sa.Text, nullable=False),
        sa.Column("usages_json", sa.Text, nullable=False),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False),
        sa.Column("reviewed_by", sa.String(200)),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("review_comment", sa.String(2000)),
        sa.Column("hub_invoice_id", sa.String(64)),
        sa.Column("exported_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
    )
    op.create_index("ix_document_status", "document", ["status"])
    op.create_index("ix_document_next_attempt_at", "document", ["next_attempt_at"])
    op.create_index("ix_document_created_at", "document", ["created_at"])
    op.create_table(
        "daily_spend",
        sa.Column("day", sa.Date, primary_key=True),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("daily_spend")
    op.drop_table("document")
