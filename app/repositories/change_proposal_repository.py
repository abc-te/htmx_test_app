from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.change_proposal import ChangeProposal, MigrationApplication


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
