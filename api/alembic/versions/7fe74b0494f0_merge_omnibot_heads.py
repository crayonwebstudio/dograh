"""merge omnibot adapter and gaps heads

Revision ID: 7fe74b0494f0
Revises: 9c4e7a2b1d60, b7c2e9a41f05
Create Date: 2026-12-08

Merge of the two OmniBot migration heads: the adapter migration
(omnibot_businesses table) and the gaps migration (omnibot gap
tables). No schema change, merge only.
"""

from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = "7fe74b0494f0"
down_revision: Union[str, Sequence[str], None] = (
    "9c4e7a2b1d60",
    "b7c2e9a41f05",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
