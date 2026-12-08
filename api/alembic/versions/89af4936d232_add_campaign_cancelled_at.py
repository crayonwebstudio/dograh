"""add cancelled_at to campaigns

Revision ID: 89af4936d232
Revises: 7fe74b0494f0
Create Date: 2026-12-08

Adds the cancelled_at timestamp to campaigns. Cancelling is final: a
cancelled campaign never resumes. The campaign_state enum has no
cancelled value, so this timestamp is the marker and the adapter maps
it to status "cancelled".
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "89af4936d232"
down_revision: Union[str, None] = "7fe74b0494f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "campaigns",
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("campaigns", "cancelled_at")
