"""place names: photos point at PlaceName rows instead of holding location/country/state/city text

Each kind's names are grouped whatever their capitals or spacing; the spelling most photos use
becomes the name. Past edits of the four fields (Undo history) are rewritten to the new ids, so
undoing an edit made before this still works.

Revision ID: a7c2e9d4f1b3
Revises: f1a3c5e7b9d2
Create Date: 2026-11-16 16:00:00.000000
"""
import json
from collections import Counter
from typing import Sequence, Union

import sqlalchemy as sa
import sqlmodel
from alembic import op

revision: str = 'a7c2e9d4f1b3'
down_revision: Union[str, None] = 'f1a3c5e7b9d2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KINDS = ('location', 'country', 'state', 'city')


def _tidy(t):
    return ' '.join(t.split())


def _key(t):
    return _tidy(t).casefold()


def _text(v):
    """An edit's old/new value as stored (JSON text) → the string, or None."""
    if v is None:
        return None
    try:
        v = json.loads(v)
    except (TypeError, ValueError):
        pass
    return v if isinstance(v, str) and _tidy(v) else None


def upgrade() -> None:
    op.create_table(
        'placename',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('kind', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('key', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.UniqueConstraint('kind', 'key'),
    )
    op.create_index('ix_placename_kind', 'placename', ['kind'])
    with op.batch_alter_table('photo') as b:
        for k in KINDS:
            b.add_column(sa.Column(f'{k}_id', sa.Integer(), nullable=True))
            b.create_index(f'ix_photo_{k}_id', [f'{k}_id'])

    conn = op.get_bind()
    for k in KINDS:
        on_photos = Counter(_tidy(v) for (v,) in conn.execute(sa.text(f'SELECT {k} FROM photo WHERE {k} IS NOT NULL')) if _tidy(v))
        in_history = [t for row in conn.execute(sa.text("SELECT old, new FROM edit WHERE entity='photo' AND field=:f"), {'f': k})
                      for t in map(_text, row) if t]
        spellings: dict[str, Counter] = {}
        for t, n in on_photos.items():
            spellings.setdefault(_key(t), Counter())[t] += n
        for t in in_history:
            spellings.setdefault(_key(t), Counter())[_tidy(t)] += 0
        ids = {}
        for key, c in spellings.items():
            name = max(c, key=lambda t: (c[t], t))  # the spelling most photos use
            r = conn.execute(sa.text('INSERT INTO placename (kind, name, key) VALUES (:k, :n, :key)'), {'k': k, 'n': name, 'key': key})
            ids[key] = r.lastrowid
        for (pid, v) in conn.execute(sa.text(f'SELECT id, {k} FROM photo WHERE {k} IS NOT NULL')).fetchall():
            if _tidy(v):
                conn.execute(sa.text(f'UPDATE photo SET {k}_id = :i WHERE id = :p'), {'i': ids[_key(v)], 'p': pid})
        for (eid, old, new) in conn.execute(sa.text("SELECT id, old, new FROM edit WHERE entity='photo' AND field=:f"), {'f': k}).fetchall():
            o, n = _text(old), _text(new)
            conn.execute(sa.text('UPDATE edit SET field = :f, old = :o, new = :n WHERE id = :e'), {
                'f': f'{k}_id', 'e': eid,
                'o': json.dumps(ids[_key(o)]) if o else None, 'n': json.dumps(ids[_key(n)]) if n else None})

    with op.batch_alter_table('photo') as b:
        for k in KINDS:
            b.drop_column(k)


def downgrade() -> None:
    with op.batch_alter_table('photo') as b:
        for k in KINDS:
            b.add_column(sa.Column(k, sqlmodel.sql.sqltypes.AutoString(), nullable=True))
    conn = op.get_bind()
    names = {i: n for i, n in conn.execute(sa.text('SELECT id, name FROM placename'))}
    for k in KINDS:
        conn.execute(sa.text(f'UPDATE photo SET {k} = (SELECT name FROM placename WHERE placename.id = photo.{k}_id)'))
        for (eid, old, new) in conn.execute(sa.text("SELECT id, old, new FROM edit WHERE entity='photo' AND field=:f"), {'f': f'{k}_id'}).fetchall():
            # SQLite hands back a stored JSON number as a number, text as JSON text.
            o, n = (json.loads(v) if isinstance(v, (str, bytes)) else v for v in (old, new))
            conn.execute(sa.text('UPDATE edit SET field = :f, old = :o, new = :n WHERE id = :e'), {
                'f': k, 'e': eid, 'o': json.dumps(names.get(o)) if o else None, 'n': json.dumps(names.get(n)) if n else None})
    with op.batch_alter_table('photo') as b:
        for k in KINDS:
            b.drop_index(f'ix_photo_{k}_id')
            b.drop_column(f'{k}_id')
    op.drop_index('ix_placename_kind', 'placename')
    op.drop_table('placename')
