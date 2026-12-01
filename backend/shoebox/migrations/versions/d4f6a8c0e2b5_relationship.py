"""relationship: family facts people state (parent, spouse, sibling, half-sibling)

Revision ID: d4f6a8c0e2b5
Revises: c9e2b4d6f8a1
Create Date: 2026-11-17 14:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = 'd4f6a8c0e2b5'
down_revision: Union[str, None] = 'c9e2b4d6f8a1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'relationship',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('kind', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('a_id', sa.Integer(), sa.ForeignKey('person.id'), nullable=False),
        sa.Column('b_id', sa.Integer(), sa.ForeignKey('person.id'), nullable=False),
        sa.UniqueConstraint('kind', 'a_id', 'b_id'),
    )
    op.create_index('ix_relationship_a_id', 'relationship', ['a_id'])
    op.create_index('ix_relationship_b_id', 'relationship', ['b_id'])


def downgrade() -> None:
    op.drop_index('ix_relationship_b_id', 'relationship')
    op.drop_index('ix_relationship_a_id', 'relationship')
    op.drop_table('relationship')
