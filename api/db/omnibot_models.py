"""OmniBot adapter models.

New file, separate from api/db/models.py (owned by another worker).
OmnibotBusiness maps a platform business_id to a Dograh organization
and to the Dograh API key minted for that org. Only the key id is
stored, never the raw key: Dograh stores only the key hash, the raw
key is shown once at mint time and must be kept by the operator.
"""

from datetime import UTC, datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String

from api.db.models import Base


class OmnibotBusiness(Base):
    """Platform business to Dograh organization mapping."""

    __tablename__ = "omnibot_businesses"

    id = Column(Integer, primary_key=True, index=True)
    business_id = Column(String, unique=True, nullable=False, index=True)
    organization_id = Column(
        Integer, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    dograh_api_key_id = Column(
        Integer, ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True
    )
    dlt_approved = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at = Column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )
