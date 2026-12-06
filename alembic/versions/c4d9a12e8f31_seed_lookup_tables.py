"""Seed lookup tables (roles, status, priorities, categories)

Revision ID: c4d9a12e8f31
Revises: b8e2f41c9a10
Create Date: 2026-12-06 20:21:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c4d9a12e8f31'
down_revision: Union[str, Sequence[str], None] = 'b8e2f41c9a10'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Seed required lookup rows and sync PostgreSQL serial sequences."""
    op.execute(
        """
        INSERT INTO roles (id, name, description) VALUES
            (1, 'user', 'Customer/User Role'),
            (2, 'agent', 'Agent Role'),
            (3, 'manager', 'Manager Role'),
            (4, 'admin', 'Admin Role')
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO status (id, name, description) VALUES
            (1, 'New', 'New ticket'),
            (2, 'Assigned', 'Ticket assigned'),
            (3, 'In Progress', 'In progress'),
            (4, 'On Hold', 'On hold'),
            (5, 'Resolved', 'Resolved'),
            (6, 'Closed', 'Closed'),
            (7, 'Reopened', 'Reopened')
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO priorities (id, name, description) VALUES
            (1, 'Low', 'Low priority'),
            (2, 'Medium', 'Medium priority'),
            (3, 'High', 'High priority'),
            (4, 'Critical', 'Critical priority')
        ON CONFLICT DO NOTHING
        """
    )
    op.execute(
        """
        INSERT INTO categories (id, name, description) VALUES
            (1, 'General', 'General inquiries'),
            (2, 'Technical', 'Technical issues')
        ON CONFLICT DO NOTHING
        """
    )

    for table in ('roles', 'status', 'priorities', 'categories'):
        op.execute(
            f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), COALESCE((SELECT MAX(id) FROM {table}), 1))"
        )


def downgrade() -> None:
    """Remove seeded lookup rows."""
    op.execute("DELETE FROM categories WHERE id IN (1, 2)")
    op.execute("DELETE FROM priorities WHERE id IN (1, 2, 3, 4)")
    op.execute("DELETE FROM status WHERE id IN (1, 2, 3, 4, 5, 6, 7)")
    op.execute("DELETE FROM roles WHERE id IN (1, 2, 3, 4)")
