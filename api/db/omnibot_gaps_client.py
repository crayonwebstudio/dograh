"""DB client for the OmniBot gap tables (voices, retention, DLT, plan packs).

All queries are organization-scoped. Routes and services must use these
methods, never open a session or import SQLAlchemy directly.
"""

from datetime import UTC, datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, select
from sqlalchemy.future import select as future_select

from api.db.base_client import BaseDBClient
from api.db.models import (
    ConsentRecordModel,
    DltApprovalModel,
    PlanPackModel,
    RetentionSettingModel,
    VoiceRecordModel,
    WorkflowModel,
    WorkflowRunModel,
)


class OmnibotGapsClient(BaseDBClient):
    # -- Voices -----------------------------------------------------------

    async def create_voice_record(
        self,
        organization_id: int,
        provider: str,
        name: str,
        language: str,
        provider_voice_id: Optional[str] = None,
        cloned_flag: bool = False,
        consent_record_id: Optional[str] = None,
        status: str = "processing",
        sample_storage_key: Optional[str] = None,
    ) -> VoiceRecordModel:
        async with self.async_session() as session:
            row = VoiceRecordModel(
                organization_id=organization_id,
                provider=provider,
                provider_voice_id=provider_voice_id,
                name=name,
                language=language,
                cloned_flag=cloned_flag,
                consent_record_id=consent_record_id,
                status=status,
                sample_storage_key=sample_storage_key,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def get_voice_record(
        self, voice_id: str, organization_id: int
    ) -> Optional[VoiceRecordModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(VoiceRecordModel).where(
                    VoiceRecordModel.voice_id == voice_id,
                    VoiceRecordModel.organization_id == organization_id,
                )
            )
            return result.scalars().first()

    async def list_voice_records(
        self,
        organization_id: int,
        language: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> List[VoiceRecordModel]:
        async with self.async_session() as session:
            query = select(VoiceRecordModel).where(
                VoiceRecordModel.organization_id == organization_id
            )
            if language:
                query = query.where(VoiceRecordModel.language == language)
            if provider:
                query = query.where(VoiceRecordModel.provider == provider)
            result = await session.execute(
                query.order_by(VoiceRecordModel.created_at.desc())
            )
            return list(result.scalars().all())

    async def update_voice_record(
        self, voice_id: str, organization_id: int, **fields: Any
    ) -> Optional[VoiceRecordModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(VoiceRecordModel).where(
                    VoiceRecordModel.voice_id == voice_id,
                    VoiceRecordModel.organization_id == organization_id,
                )
            )
            row = result.scalars().first()
            if not row:
                return None
            for key, value in fields.items():
                if hasattr(row, key):
                    setattr(row, key, value)
            await session.commit()
            await session.refresh(row)
            return row

    async def delete_voice_record(
        self, voice_id: str, organization_id: int
    ) -> bool:
        async with self.async_session() as session:
            result = await session.execute(
                delete(VoiceRecordModel).where(
                    VoiceRecordModel.voice_id == voice_id,
                    VoiceRecordModel.organization_id == organization_id,
                )
            )
            await session.commit()
            return result.rowcount > 0

    async def create_consent_record(
        self, voice_id: str, consent_statement: str, confirmed_at: datetime
    ) -> ConsentRecordModel:
        async with self.async_session() as session:
            row = ConsentRecordModel(
                voice_id=voice_id,
                consent_statement=consent_statement,
                confirmed_at=confirmed_at,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    # -- Retention ---------------------------------------------------------

    async def get_retention_setting(
        self, organization_id: int
    ) -> Optional[RetentionSettingModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(RetentionSettingModel).where(
                    RetentionSettingModel.organization_id == organization_id
                )
            )
            return result.scalars().first()

    async def list_retention_settings(self) -> List[RetentionSettingModel]:
        async with self.async_session() as session:
            result = await session.execute(select(RetentionSettingModel))
            return list(result.scalars().all())

    async def upsert_retention_setting(
        self,
        organization_id: int,
        retention_type: str,
        retention_value: int,
        next_deletion_run: Optional[datetime] = None,
    ) -> RetentionSettingModel:
        async with self.async_session() as session:
            result = await session.execute(
                select(RetentionSettingModel).where(
                    RetentionSettingModel.organization_id == organization_id
                )
            )
            row = result.scalars().first()
            if row is None:
                row = RetentionSettingModel(
                    organization_id=organization_id,
                    retention_type=retention_type,
                    retention_value=retention_value,
                    next_deletion_run=next_deletion_run,
                )
                session.add(row)
            else:
                row.retention_type = retention_type
                row.retention_value = retention_value
                if next_deletion_run is not None:
                    row.next_deletion_run = next_deletion_run
            await session.commit()
            await session.refresh(row)
            return row

    async def update_retention_progress(
        self,
        organization_id: int,
        oldest_call_kept: Optional[datetime],
        next_deletion_run: datetime,
    ) -> None:
        async with self.async_session() as session:
            result = await session.execute(
                select(RetentionSettingModel).where(
                    RetentionSettingModel.organization_id == organization_id
                )
            )
            row = result.scalars().first()
            if row is None:
                return
            row.oldest_call_kept = oldest_call_kept
            row.next_deletion_run = next_deletion_run
            await session.commit()

    async def list_runs_older_than(
        self, organization_id: int, cutoff: datetime, limit: int = 500
    ) -> List[WorkflowRunModel]:
        """Runs eligible for a days-based purge: completed, not on legal hold,
        not already soft deleted, created before the cutoff."""
        async with self.async_session() as session:
            query = (
                select(WorkflowRunModel)
                .join(WorkflowModel, WorkflowRunModel.workflow_id == WorkflowModel.id)
                .where(
                    WorkflowModel.organization_id == organization_id,
                    WorkflowRunModel.created_at < cutoff,
                    WorkflowRunModel.deleted_at.is_(None),
                    WorkflowRunModel.legal_hold.isnot(True),
                )
                .order_by(WorkflowRunModel.created_at.asc())
                .limit(limit)
            )
            result = await session.execute(query)
            return list(result.scalars().all())

    async def list_runs_beyond_count(
        self, organization_id: int, keep: int, limit: int = 500
    ) -> List[WorkflowRunModel]:
        """Runs beyond the newest `keep` runs for a call_count retention."""
        async with self.async_session() as session:
            subquery = (
                select(WorkflowRunModel.id)
                .join(
                    WorkflowModel,
                    WorkflowRunModel.workflow_id == WorkflowModel.id,
                )
                .where(
                    WorkflowModel.organization_id == organization_id,
                    WorkflowRunModel.deleted_at.is_(None),
                    WorkflowRunModel.legal_hold.isnot(True),
                )
                .order_by(WorkflowRunModel.created_at.desc())
                .offset(keep)
                .limit(limit)
            )
            result = await session.execute(
                select(WorkflowRunModel).where(WorkflowRunModel.id.in_(subquery))
            )
            return list(result.scalars().all())

    async def oldest_kept_run_created_at(
        self, organization_id: int
    ) -> Optional[datetime]:
        async with self.async_session() as session:
            result = await session.execute(
                select(WorkflowRunModel.created_at)
                .join(
                    WorkflowModel,
                    WorkflowRunModel.workflow_id == WorkflowModel.id,
                )
                .where(
                    WorkflowModel.organization_id == organization_id,
                    WorkflowRunModel.deleted_at.is_(None),
                )
                .order_by(WorkflowRunModel.created_at.asc())
                .limit(1)
            )
            row = result.first()
            return row[0] if row else None

    # -- Runs: soft delete, handover bookkeeping, analytics ----------------

    async def get_run_for_organization(
        self, run_id: int, organization_id: int
    ) -> Optional[WorkflowRunModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(WorkflowRunModel)
                .join(
                    WorkflowModel,
                    WorkflowRunModel.workflow_id == WorkflowModel.id,
                )
                .where(
                    WorkflowRunModel.id == run_id,
                    WorkflowModel.organization_id == organization_id,
                )
            )
            return result.scalars().first()

    async def soft_delete_run(
        self, run_id: int, organization_id: int
    ) -> Optional[WorkflowRunModel]:
        """Soft delete a run: mark deleted_at and clear the storage keys.

        The caller deletes the S3 recording and transcript objects first, in
        that order, then calls this. The row is kept so the deletion is
        auditable and so a later purge pass never reprocesses it.
        """
        async with self.async_session() as session:
            result = await session.execute(
                select(WorkflowRunModel)
                .join(
                    WorkflowModel,
                    WorkflowRunModel.workflow_id == WorkflowModel.id,
                )
                .where(
                    WorkflowRunModel.id == run_id,
                    WorkflowModel.organization_id == organization_id,
                )
            )
            run = result.scalars().first()
            if not run:
                return None
            run.deleted_at = datetime.now(UTC)
            run.recording_url = None
            run.transcript_url = None
            await session.commit()
            await session.refresh(run)
            return run

    async def record_run_handover(
        self,
        run_id: int,
        failure_count: int,
        handover_flag: bool,
        annotations_patch: Optional[Dict[str, Any]] = None,
    ) -> Optional[WorkflowRunModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(WorkflowRunModel).where(WorkflowRunModel.id == run_id)
            )
            run = result.scalars().first()
            if not run:
                return None
            run.failure_count = failure_count
            run.handover_flag = handover_flag
            merged = dict(run.annotations or {})
            merged.update(annotations_patch or {})
            merged["failure_count"] = failure_count
            merged["handover_flag"] = handover_flag
            run.annotations = merged
            await session.commit()
            await session.refresh(run)
            return run

    async def set_run_recording_disclosure(
        self, run_id: int, disclosed: bool
    ) -> Optional[WorkflowRunModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(WorkflowRunModel).where(WorkflowRunModel.id == run_id)
            )
            run = result.scalars().first()
            if not run:
                return None
            run.recording_disclosure = disclosed
            merged = dict(run.annotations or {})
            merged["recording_disclosure"] = disclosed
            run.annotations = merged
            await session.commit()
            await session.refresh(run)
            return run

    async def list_runs_for_analytics(
        self,
        organization_id: int,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        workflow_id: Optional[int] = None,
    ) -> List[WorkflowRunModel]:
        async with self.async_session() as session:
            query = (
                select(WorkflowRunModel)
                .join(
                    WorkflowModel,
                    WorkflowRunModel.workflow_id == WorkflowModel.id,
                )
                .where(
                    WorkflowModel.organization_id == organization_id,
                    WorkflowRunModel.deleted_at.is_(None),
                )
            )
            if start is not None:
                query = query.where(WorkflowRunModel.created_at >= start)
            if end is not None:
                query = query.where(WorkflowRunModel.created_at <= end)
            if workflow_id is not None:
                query = query.where(WorkflowRunModel.workflow_id == workflow_id)
            result = await session.execute(
                query.order_by(WorkflowRunModel.created_at.asc())
            )
            return list(result.scalars().all())

    # -- DLT ---------------------------------------------------------------

    async def get_dlt_approval(
        self, organization_id: int
    ) -> Optional[DltApprovalModel]:
        async with self.async_session() as session:
            result = await session.execute(
                select(DltApprovalModel)
                .where(DltApprovalModel.organization_id == organization_id)
                .order_by(DltApprovalModel.updated_at.desc())
                .limit(1)
            )
            return result.scalars().first()

    async def upsert_dlt_approval(
        self,
        organization_id: int,
        status: str,
        entity_id: Optional[str] = None,
        header: Optional[str] = None,
        approved_at: Optional[datetime] = None,
    ) -> DltApprovalModel:
        async with self.async_session() as session:
            result = await session.execute(
                select(DltApprovalModel).where(
                    DltApprovalModel.organization_id == organization_id,
                    DltApprovalModel.entity_id == entity_id,
                    DltApprovalModel.header == header,
                )
            )
            row = result.scalars().first()
            if row is None:
                row = DltApprovalModel(
                    organization_id=organization_id,
                    entity_id=entity_id,
                    header=header,
                    status=status,
                    approved_at=approved_at,
                )
                session.add(row)
            else:
                row.status = status
                row.approved_at = approved_at
            await session.commit()
            await session.refresh(row)
            return row

    # -- Plan packs ---------------------------------------------------------

    async def list_plan_packs(
        self, organization_id: Optional[int] = None
    ) -> List[PlanPackModel]:
        async with self.async_session() as session:
            query = select(PlanPackModel).where(PlanPackModel.is_active.is_(True))
            if organization_id is not None:
                query = query.where(
                    (PlanPackModel.organization_id.is_(None))
                    | (PlanPackModel.organization_id == organization_id)
                )
            result = await session.execute(
                query.order_by(PlanPackModel.credits.asc())
            )
            return list(result.scalars().all())
