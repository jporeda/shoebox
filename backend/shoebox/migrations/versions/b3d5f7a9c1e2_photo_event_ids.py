"""photo events: a set of events per photo (Christmas and a birthday), not just one

Each photo's event_instance_id becomes a one-item event_ids list. Past edits of the event (Undo
history) are rewritten to lists, so undoing an edit made before this still works.

Revision ID: b3d5f7a9c1e2
Revises: a7c2e9d4f1b3
Create Date: 2026-11-17 10:00:00.000000
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'b3d5f7a9c1e2'
down_revision: Union[str, None] = 'a7c2e9d4f1b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _load(v):
    """An edit's old/new value as stored (JSON text; SQLite may hand back a bare number)."""
    if isinstance(v, (str, bytes)):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def upgrade() -> None:
    with op.batch_alter_table('photo') as b:
        b.add_column(sa.Column('event_ids', sa.JSON(), nullable=True))
    conn = op.get_bind()
    conn.execute(sa.text("UPDATE photo SET event_ids = '[]'"))
    conn.execute(sa.text(
        "UPDATE photo SET event_ids = json_array(event_instance_id) WHERE event_instance_id IS NOT NULL"))
    for (eid, old, new) in conn.execute(sa.text(
            "SELECT id, old, new FROM edit WHERE entity='photo' AND field='event_instance_id'")).fetchall():
        o, n = _load(old), _load(new)
        conn.execute(sa.text("UPDATE edit SET field='event_ids', old=:o, new=:n WHERE id=:i"), {
            'o': json.dumps([o] if isinstance(o, int) else []),
            'n': json.dumps([n] if isinstance(n, int) else []),
            'i': eid,
        })
    with op.batch_alter_table('photo') as b:
        b.drop_index('ix_photo_event_instance_id')
        b.drop_column('event_instance_id')


def downgrade() -> None:
    """Back to one event per photo: the first of each photo's events."""
    with op.batch_alter_table('photo') as b:
        b.add_column(sa.Column('event_instance_id', sa.Integer(), nullable=True))
        b.create_index('ix_photo_event_instance_id', ['event_instance_id'])
        b.create_foreign_key('fk_photo_event_instance_id', 'eventinstance', ['event_instance_id'], ['id'])
    conn = op.get_bind()
    for (pid, ids) in conn.execute(sa.text("SELECT id, event_ids FROM photo")).fetchall():
        ids = _load(ids) or []
        if ids:
            conn.execute(sa.text("UPDATE photo SET event_instance_id=:e WHERE id=:p"), {'e': ids[0], 'p': pid})
    for (eid, old, new) in conn.execute(sa.text(
            "SELECT id, old, new FROM edit WHERE entity='photo' AND field='event_ids'")).fetchall():
        o, n = _load(old) or [], _load(new) or []
        conn.execute(sa.text("UPDATE edit SET field='event_instance_id', old=:o, new=:n WHERE id=:i"), {
            'o': json.dumps(o[0] if o else None), 'n': json.dumps(n[0] if n else None), 'i': eid})
    with op.batch_alter_table('photo') as b:
        b.drop_column('event_ids')
