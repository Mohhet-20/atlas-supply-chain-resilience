"""probabilistic stockout simulation on stockout findings

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-20

Adds one nullable JSON column, ``stockout_findings.simulation``, holding the optional Monte Carlo result (``stk-mc-1``)
next to the deterministic projection. Existing rows keep NULL: they were produced without a simulation.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: Union[str, None] = "0023"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("stockout_findings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("simulation", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("stockout_findings", schema=None) as batch_op:
        batch_op.drop_column("simulation")
