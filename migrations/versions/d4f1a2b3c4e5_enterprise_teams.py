"""Enterprise teams: teams, team_members, team_invitations, team_tasks

Revision ID: d4f1a2b3c4e5
Revises: c9d8e7f6a5b4
Create Date: 2026-12-14

Built for real on the live tables. No billing/whitelabel tables: no payment
processor or custom-domain verification is configured, so tables for them
would be dead objects (the archived code in archive/enterprise/ stays as
reference only).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = 'd4f1a2b3c4e5'
down_revision = 'c9d8e7f6a5b4'
branch_labels = None
depends_on = None


def _exists(name):
    return inspect(op.get_bind()).has_table(name)


def upgrade():
    if not _exists('teams'):
        op.create_table(
            'teams',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('name', sa.String(100), nullable=False),
            sa.Column('description', sa.Text(), nullable=True),
            sa.Column('created_by', sa.Integer(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.Column('updated_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['created_by'], ['users.id'], name='fk_team_created_by'),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index('ix_teams_created_by', 'teams', ['created_by'])
    if not _exists('team_members'):
        op.create_table(
            'team_members',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('team_id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('role', sa.String(20), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['team_id'], ['teams.id'], name='fk_member_team'),
            sa.ForeignKeyConstraint(['user_id'], ['users.id'], name='fk_member_user'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('team_id', 'user_id', name='uq_team_member'),
        )
        op.create_index('ix_team_members_team_id', 'team_members', ['team_id'])
        op.create_index('ix_team_members_user_id', 'team_members', ['user_id'])
    if not _exists('team_invitations'):
        op.create_table(
            'team_invitations',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('team_id', sa.Integer(), nullable=False),
            sa.Column('email', sa.String(255), nullable=False),
            sa.Column('role', sa.String(20), nullable=False),
            sa.Column('token_hash', sa.String(64), nullable=False),
            sa.Column('invited_by', sa.Integer(), nullable=False),
            sa.Column('expires_at', sa.DateTime(), nullable=False),
            sa.Column('accepted_at', sa.DateTime(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['team_id'], ['teams.id'], name='fk_invite_team'),
            sa.ForeignKeyConstraint(['invited_by'], ['users.id'], name='fk_invite_by'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('token_hash'),
        )
        op.create_index('ix_team_invitations_team_id', 'team_invitations', ['team_id'])
        op.create_index('ix_team_invitations_token_hash', 'team_invitations', ['token_hash'])
    if not _exists('team_tasks'):
        op.create_table(
            'team_tasks',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('team_id', sa.Integer(), nullable=False),
            sa.Column('task_id', sa.Integer(), nullable=False),
            sa.Column('shared_by', sa.Integer(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['team_id'], ['teams.id'], name='fk_teamtask_team'),
            sa.ForeignKeyConstraint(['task_id'], ['task.id'], name='fk_teamtask_task'),
            sa.ForeignKeyConstraint(['shared_by'], ['users.id'], name='fk_teamtask_by'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('team_id', 'task_id', name='uq_team_task'),
        )
        op.create_index('ix_team_tasks_team_id', 'team_tasks', ['team_id'])
        op.create_index('ix_team_tasks_task_id', 'team_tasks', ['task_id'])


def downgrade():
    for name in ('team_tasks', 'team_invitations', 'team_members', 'teams'):
        if _exists(name):
            op.drop_table(name)
