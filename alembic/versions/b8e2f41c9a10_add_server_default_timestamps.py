"""Add server_default now() to timestamp columns

Revision ID: b8e2f41c9a10
Revises: a7c4e91b2d03
Create Date: 2026-12-06 20:18:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b8e2f41c9a10'
down_revision: Union[str, Sequence[str], None] = 'a7c4e91b2d03'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add database-level DEFAULT now() to non-null timestamp columns."""
    op.alter_column(
        'users',
        'created_at',
        existing_type=sa.DateTime(timezone=True),
        server_default=sa.text('now()'),
        existing_nullable=False,
    )
    op.alter_column(
        'tickets',
        'created_at',
        existing_type=sa.DateTime(timezone=True),
        server_default=sa.text('now()'),
        existing_nullable=False,
    )
    op.alter_column(
        'tickets',
        'updated_at',
        existing_type=sa.DateTime(timezone=True),
        server_default=sa.text('now()'),
        existing_nullable=False,
    )
    op.alter_column(
        'TicketComments',
        'date_time',
        existing_type=sa.DateTime(timezone=True),
        server_default=sa.text('now()'),
        existing_nullable=False,
    )


def downgrade() -> None:
    """Remove database-level DEFAULT now() from timestamp columns."""
    op.alter_column(
        'TicketComments',
        'date_time',
        existing_type=sa.DateTime(timezone=True),
        server_default=None,
        existing_nullable=False,
    )
    op.alter_column(
        'tickets',
        'updated_at',
        existing_type=sa.DateTime(timezone=True),
        server_default=None,
        existing_nullable=False,
    )
    op.alter_column(
        'tickets',
        'created_at',
        existing_type=sa.DateTime(timezone=True),
        server_default=None,
        existing_nullable=False,
    )
    op.alter_column(
        'users',
        'created_at',
        existing_type=sa.DateTime(timezone=True),
        server_default=None,
        existing_nullable=False,
    )
