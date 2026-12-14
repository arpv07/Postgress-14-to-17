
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.project import MigrationProject
from app.schemas.project import ProjectCreate


class ProjectService:

    @staticmethod
    def create_project(
        db: Session,
        payload: ProjectCreate,
    ) -> MigrationProject:

        project = MigrationProject(
            name=payload.name,
            description=payload.description,
            source_version=payload.source_version,
            target_version=payload.target_version,
        )

        try:
            db.add(project)
            db.commit()
            db.refresh(project)
            return project

        except SQLAlchemyError:
            db.rollback()
            raise

    @staticmethod
    def get_project(
        db: Session,
        project_id: str,
    ) -> MigrationProject | None:

        return db.get(MigrationProject, project_id)

    @staticmethod
    def list_projects(
        db: Session,
        offset: int = 0,
        limit: int = 50,
    ) -> list[MigrationProject]:

        statement = (
            select(MigrationProject)
            .order_by(MigrationProject.created_at.desc())
            .offset(offset)
            .limit(limit)
        )

        return list(db.scalars(statement).all())
