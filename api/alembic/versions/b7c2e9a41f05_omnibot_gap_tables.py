"""OmniBot gap tables: voices, consent records, retention, DLT, plan packs.

Revision ID: b7c2e9a41f05
Revises: 3a7b91c5d402, eac3f1de7658 (merge of the two current heads)

Note: scripts/makemigrate.sh could not run in this environment (no
api/.env and no project venv), so this revision is hand-written to match
api/db/models.py. It creates the five new OmniBot tables and adds five
nullable columns to workflow_runs. Verify with `alembic heads` after a
fresh autogenerate run before deploying.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b7c2e9a41f05"
down_revision: Union[str, Sequence[str], None] = (
    "3a7b91c5d402",
    "eac3f1de7658",
)
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "omnibot_voices",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("voice_id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("provider_voice_id", sa.String(length=128), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("language", sa.String(length=8), nullable=False),
        sa.Column("cloned_flag", sa.Boolean(), nullable=False),
        sa.Column("consent_record_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("sample_storage_key", sa.String(length=512), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("voice_id"),
    )
    op.create_index(
        "ix_omnibot_voices_organization_id", "omnibot_voices", ["organization_id"]
    )
    op.create_index("ix_omnibot_voices_provider", "omnibot_voices", ["provider"])

    op.create_table(
        "omnibot_consent_records",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("consent_record_id", sa.String(length=36), nullable=False),
        sa.Column("voice_id", sa.String(length=36), nullable=False),
        sa.Column("consent_statement", sa.Text(), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("consent_record_id"),
    )
    op.create_index(
        "ix_omnibot_consent_records_voice_id",
        "omnibot_consent_records",
        ["voice_id"],
    )

    op.create_table(
        "omnibot_retention_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("retention_type", sa.String(length=16), nullable=False),
        sa.Column("retention_value", sa.Integer(), nullable=False),
        sa.Column("oldest_call_kept", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_deletion_run", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("organization_id"),
    )
    op.create_index(
        "ix_omnibot_retention_settings_org",
        "omnibot_retention_settings",
        ["organization_id"],
    )

    op.create_table(
        "omnibot_dlt_approvals",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("entity_id", sa.String(length=128), nullable=True),
        sa.Column("header", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "organization_id",
            "entity_id",
            "header",
            name="uq_omnibot_dlt_approvals_org_entity_header",
        ),
    )
    op.create_index(
        "ix_omnibot_dlt_approvals_org", "omnibot_dlt_approvals", ["organization_id"]
    )

    op.create_table(
        "omnibot_plan_packs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("pack_id", sa.String(length=64), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=True),
        sa.Column("credits", sa.Integer(), nullable=False),
        sa.Column("price", sa.Float(), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["organization_id"], ["organizations.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("pack_id"),
    )
    op.create_index(
        "ix_omnibot_plan_packs_org", "omnibot_plan_packs", ["organization_id"]
    )

    op.add_column("workflow_runs", sa.Column("handover_flag", sa.Boolean(), nullable=True))
    op.add_column("workflow_runs", sa.Column("failure_count", sa.Integer(), nullable=True))
    op.add_column(
        "workflow_runs", sa.Column("recording_disclosure", sa.Boolean(), nullable=True)
    )
    op.add_column("workflow_runs", sa.Column("legal_hold", sa.Boolean(), nullable=True))
    op.add_column(
        "workflow_runs", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("workflow_runs", "deleted_at")
    op.drop_column("workflow_runs", "legal_hold")
    op.drop_column("workflow_runs", "recording_disclosure")
    op.drop_column("workflow_runs", "failure_count")
    op.drop_column("workflow_runs", "handover_flag")
    op.drop_index("ix_omnibot_plan_packs_org", table_name="omnibot_plan_packs")
    op.drop_table("omnibot_plan_packs")
    op.drop_index("ix_omnibot_dlt_approvals_org", table_name="omnibot_dlt_approvals")
    op.drop_table("omnibot_dlt_approvals")
    op.drop_index(
        "ix_omnibot_retention_settings_org", table_name="omnibot_retention_settings"
    )
    op.drop_table("omnibot_retention_settings")
    op.drop_index(
        "ix_omnibot_consent_records_voice_id", table_name="omnibot_consent_records"
    )
    op.drop_table("omnibot_consent_records")
    op.drop_index("ix_omnibot_voices_provider", table_name="omnibot_voices")
    op.drop_index("ix_omnibot_voices_organization_id", table_name="omnibot_voices")
    op.drop_table("omnibot_voices")
