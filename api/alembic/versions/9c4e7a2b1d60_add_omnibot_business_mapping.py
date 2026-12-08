"""add omnibot business mapping table

Revision ID: 9c4e7a2b1d60
Revises: cdcf9f65913b
Create Date: 2026-12-08

Adds the omnibot_businesses table for the OmniBot adapter: it maps a
platform business_id to a Dograh organization, records the Dograh API
key minted for that org (key id only, never the raw key), and carries
the DLT approval flag used by the campaign start gate.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9c4e7a2b1d60"
down_revision: Union[str, None] = "cdcf9f65913b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "omnibot_businesses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("business_id", sa.String(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("dograh_api_key_id", sa.Integer(), nullable=True),
        sa.Column(
            "dlt_approved", sa.Boolean(), nullable=False, server_default="false"
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["dograh_api_key_id"], ["api_keys.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("business_id"),
    )
    op.create_index(
        "ix_omnibot_businesses_business_id",
        "omnibot_businesses",
        ["business_id"],
        unique=True,
    )
    op.create_index(
        "ix_omnibot_businesses_organization_id",
        "omnibot_businesses",
        ["organization_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_omnibot_businesses_organization_id",
        table_name="omnibot_businesses",
    )
    op.drop_index(
        "ix_omnibot_businesses_business_id", table_name="omnibot_businesses"
    )
    op.drop_table("omnibot_businesses")
