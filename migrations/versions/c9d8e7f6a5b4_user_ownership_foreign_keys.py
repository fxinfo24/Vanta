"""User ownership foreign keys

Revision ID: c9d8e7f6a5b4
Revises: a7c9e14f2b83
Create Date: 2026-12-14

`task.user_id` and `social_media_posts.user_id` were plain integers
(migration d1e2f3a4b5c6). Nothing stopped a row pointing at a user that
does not exist, and nothing would notice if that user was deleted.

This migration adds a real foreign key to `users.id` for both columns.

Safety, in order:
1. Orphan rows (user_id set, no such user) become NULL first. NULL rows
   are the existing pre-auth state: they stay in the table and stay
   hidden from every user. No row is deleted.
2. The constraint is added only if a foreign key on that column does not
   already exist, and only if both tables exist.

On SQLite a foreign key cannot be added with ALTER TABLE, so the table
is rebuilt with batch mode in an existing order (see each helper).
On Postgres a plain ADD CONSTRAINT is enough.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = 'c9d8e7f6a5b4'
down_revision = 'a7c9e14f2b83'
branch_labels = None
depends_on = None

# (table, column, constraint name)
TARGETS = (
    ('task', 'user_id', 'fk_task_user_id'),
    ('social_media_posts', 'user_id', 'fk_posts_user_id'),
)


def _bind():
    return op.get_bind()


def _table_exists(name):
    return inspect(_bind()).has_table(name)


def _columns(table):
    return {c['name'] for c in inspect(_bind()).get_columns(table)}


def _foreign_keys(table):
    return inspect(_bind()).get_foreign_keys(table)


def _has_fk_on(table, column):
    return any(
        column in (fk.get('constrained_columns') or [])
        for fk in _foreign_keys(table)
    )


def _clear_orphans(table, column):
    """Rows whose owner does not exist keep existing, just ownerless."""
    users = sa.table('users', sa.column('id', sa.Integer))
    tbl = sa.table(table, sa.column(column, sa.Integer))
    op.execute(
        tbl.update()
        .where(
            sa.and_(
                tbl.c[column].is_not(None),
                ~tbl.c[column].in_(sa.select(users.c.id)),
            )
        )
        .values({column: None})
    )


def _add_fk(table, column, name):
    if _bind().dialect.name == 'sqlite':
        # SQLite cannot add a foreign key in place; rebuild the table.
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.create_foreign_key(
                name, 'users', [column], ['id'],
            )
    else:
        op.create_foreign_key(
            name, table, 'users', [column], ['id'],
        )


def _drop_fk(table, column, name):
    if _bind().dialect.name == 'sqlite':
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_constraint(name, type_='foreignkey')
    else:
        op.drop_constraint(name, table, type_='foreignkey')


def upgrade():
    if not _table_exists('users'):
        return
    for table, column, name in TARGETS:
        if not _table_exists(table) or column not in _columns(table):
            continue
        if _has_fk_on(table, column):
            continue
        _clear_orphans(table, column)
        _add_fk(table, column, name)


def downgrade():
    for table, column, name in TARGETS:
        if not _table_exists(table) or column not in _columns(table):
            continue
        if _has_fk_on(table, column):
            _drop_fk(table, column, name)
