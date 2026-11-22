"""resultado da venda

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-22 18:01:12.528272+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0009'
down_revision: str | Sequence[str] | None = '0008'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Conversas que já existem entram como venda em aberto, sem sugestão nem chance (a próxima
    # análise preenche). server_default: as colunas obrigatórias de texto entram vazias.
    op.add_column('conversations', sa.Column('outcome', sa.String(length=40), nullable=True))
    op.add_column('conversations', sa.Column('outcome_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('conversations', sa.Column('outcome_value_cents', sa.BigInteger(), nullable=True))
    op.add_column('conversations', sa.Column('outcome_reason', sa.String(length=20), nullable=True))
    op.add_column('conversations', sa.Column('outcome_note', sa.Text(), nullable=False, server_default=''))
    op.add_column('conversations', sa.Column('outcome_source', sa.String(length=20), nullable=True))
    op.add_column('conversations', sa.Column('outcome_by_label', sa.String(length=200), nullable=False, server_default=''))
    op.add_column('conversations', sa.Column('outcome_by_user_id', sa.Uuid(), nullable=True))
    op.add_column('conversations', sa.Column('outcome_suggestion', sa.String(length=10), nullable=True))
    op.add_column('conversations', sa.Column('outcome_dismissed', sa.String(length=64), nullable=False, server_default=''))
    op.add_column('conversations', sa.Column('chance', sa.String(length=10), nullable=True))
    op.create_foreign_key(op.f('fk_conversations_outcome_by_user_id_users'), 'conversations', 'users', ['outcome_by_user_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    op.drop_constraint(op.f('fk_conversations_outcome_by_user_id_users'), 'conversations', type_='foreignkey')
    op.drop_column('conversations', 'chance')
    op.drop_column('conversations', 'outcome_dismissed')
    op.drop_column('conversations', 'outcome_suggestion')
    op.drop_column('conversations', 'outcome_by_user_id')
    op.drop_column('conversations', 'outcome_by_label')
    op.drop_column('conversations', 'outcome_source')
    op.drop_column('conversations', 'outcome_note')
    op.drop_column('conversations', 'outcome_reason')
    op.drop_column('conversations', 'outcome_value_cents')
    op.drop_column('conversations', 'outcome_at')
    op.drop_column('conversations', 'outcome')
