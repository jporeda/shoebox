"""person: birthday month and day, and maiden name

Revision ID: c9e2b4d6f8a1
Revises: b3d5f7a9c1e2
Create Date: 2026-11-17 12:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = 'c9e2b4d6f8a1'
down_revision: Union[str, None] = 'b3d5f7a9c1e2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('person') as b:
        b.add_column(sa.Column('birth_month', sa.Integer(), nullable=True))
        b.add_column(sa.Column('birth_day', sa.Integer(), nullable=True))
        b.add_column(sa.Column('maiden_name', sqlmodel.sql.sqltypes.AutoString(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('person') as b:
        b.drop_column('maiden_name')
        b.drop_column('birth_day')
        b.drop_column('birth_month')
