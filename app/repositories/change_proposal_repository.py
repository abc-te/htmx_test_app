from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.change_proposal import ChangeProposal, ChangeProposalSnapshot, MigrationApplication


class ChangeProposalRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, proposal_id: int) -> ChangeProposal | None:
        return self.db.get(ChangeProposal, proposal_id)

    def get_with_applications(self, proposal_id: int) -> ChangeProposal | None:
        return self.db.scalar(
            select(ChangeProposal)
            .options(selectinload(ChangeProposal.applications))
            .where(ChangeProposal.id == proposal_id)
        )

    def list_by_table(self, table_id: int) -> list[ChangeProposal]:
        return list(
            self.db.scalars(
                select(ChangeProposal)
                .where(ChangeProposal.table_id == table_id)
                .order_by(ChangeProposal.updated_at.desc(), ChangeProposal.id.desc())
            )
        )

    def add(self, row: ChangeProposal) -> ChangeProposal:
        self.db.add(row)
        self.db.flush()
        return row


class ChangeProposalSnapshotRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, proposal_id: int, kind: str) -> ChangeProposalSnapshot | None:
        return self.db.scalar(
            select(ChangeProposalSnapshot).where(
                ChangeProposalSnapshot.proposal_id == proposal_id, ChangeProposalSnapshot.kind == kind
            )
        )

    def save(self, proposal_id: int, kind: str, data: dict, user_id: int) -> ChangeProposalSnapshot:
        row = self.get(proposal_id, kind)
        if row is None:
            row = ChangeProposalSnapshot(proposal_id=proposal_id, kind=kind)
            self.db.add(row)
        row.data = data
        row.created_at = datetime.now(timezone.utc)
        row.created_by = user_id
        return row

    def delete(self, proposal_id: int, kind: str) -> None:
        row = self.get(proposal_id, kind)
        if row is not None:
            self.db.delete(row)


class MigrationApplicationRepository:
    def __init__(self, db: Session):
        self.db = db

    def list_by_proposal(self, proposal_id: int) -> list[MigrationApplication]:
        return list(
            self.db.scalars(
                select(MigrationApplication)
                .where(MigrationApplication.proposal_id == proposal_id)
                .order_by(MigrationApplication.applied_at.desc(), MigrationApplication.id.desc())
            )
        )

    def add(self, row: MigrationApplication) -> MigrationApplication:
        self.db.add(row)
        self.db.flush()
        return row
