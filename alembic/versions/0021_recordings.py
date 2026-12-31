"""Recordings: transcript by speaker, summary and where the audio is kept.

Revision identifiers:
    revision = "0021"
    down_revision = "0020"
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

_JSONB = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    """Create the recordings table."""
    op.create_table(
        "recordings",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(length=36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="uploading"),
        sa.Column("audio_file", sa.String(length=64), nullable=True),
        sa.Column("speakers_wanted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("percent", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("step", sa.String(length=120), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("seconds", sa.Float(), nullable=True),
        sa.Column("separated", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("turns", _JSONB, nullable=False),
        sa.Column("names", _JSONB, nullable=False),
        sa.Column("summary", _JSONB, nullable=True),
        sa.Column("summary_stale", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "status IN ('uploading', 'queued', 'processing', 'done', 'failed')",
            name="ck_recordings_status",
        ),
    )
    op.create_index("ix_recordings_user_created", "recordings", ["user_id", "created_at"])
    op.create_index("ix_recordings_status", "recordings", ["status"])


def downgrade() -> None:
    """Drop the recordings table; audio files on disk are left alone."""
    op.drop_index("ix_recordings_status", table_name="recordings")
    op.drop_index("ix_recordings_user_created", table_name="recordings")
    op.drop_table("recordings")
