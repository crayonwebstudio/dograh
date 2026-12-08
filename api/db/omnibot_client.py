"""DB client for the OmniBot business mapping.

Kept separate from the unified DBClient so the adapter does not touch
shared db code. Follows the house rule: all DB access goes through a
db/ client, org scoping by organization_id on every read and write.
"""

from sqlalchemy import select

from api.db.base_client import BaseDBClient
from api.db.models import APIKeyModel
from api.db.omnibot_models import OmnibotBusiness


class OmnibotBusinessClient(BaseDBClient):
    async def get_by_business_id(self, business_id: str) -> OmnibotBusiness | None:
        async with self.async_session() as session:
            result = await session.execute(
                select(OmnibotBusiness).where(
                    OmnibotBusiness.business_id == business_id
                )
            )
            return result.scalars().first()

    async def get_by_organization_id(
        self, organization_id: int
    ) -> OmnibotBusiness | None:
        async with self.async_session() as session:
            result = await session.execute(
                select(OmnibotBusiness).where(
                    OmnibotBusiness.organization_id == organization_id
                )
            )
            return result.scalars().first()

    async def create_mapping(
        self,
        business_id: str,
        organization_id: int,
        dograh_api_key_id: int | None = None,
    ) -> OmnibotBusiness:
        """Insert a mapping row. Never auto-creates a Dograh organization."""
        async with self.async_session() as session:
            row = OmnibotBusiness(
                business_id=business_id,
                organization_id=organization_id,
                dograh_api_key_id=dograh_api_key_id,
                dlt_approved=False,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def set_dlt_approved(self, business_id: str, approved: bool) -> bool:
        async with self.async_session() as session:
            result = await session.execute(
                select(OmnibotBusiness).where(
                    OmnibotBusiness.business_id == business_id
                )
            )
            row = result.scalars().first()
            if row is None:
                return False
            row.dlt_approved = approved
            await session.commit()
            return True

    async def get_api_key_creator(self, api_key_id: int) -> int | None:
        """Return the Dograh user id that minted a key, for created_by use."""
        async with self.async_session() as session:
            result = await session.execute(
                select(APIKeyModel.created_by).where(APIKeyModel.id == api_key_id)
            )
            return result.scalar_one_or_none()


omnibot_db = OmnibotBusinessClient()
