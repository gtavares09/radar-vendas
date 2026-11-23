"""resumo semanal

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-22 23:13:08.849089+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0010'
down_revision: str | Sequence[str] | None = '0009'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Canais que já existem continuam só com os avisos de alerta: o resumo é opt-in.
    op.add_column('notification_channels', sa.Column('weekly_digest', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('notification_channels', sa.Column('last_digest_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('notification_channels', 'last_digest_at')
    op.drop_column('notification_channels', 'weekly_digest')
