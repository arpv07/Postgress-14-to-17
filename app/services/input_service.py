from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.input_source import InputSource
from app.schemas.input_source import (
    DumpUploadResponse,
    DumpValidationResult,
    InputCreate,
    InputRead,
    InputStatus,
    InputType,
)
from app.services.dump_service import DumpService


class InputService:

    @staticmethod
    def create_input(
        db: Session,
        project_id: str,
        payload: InputCreate,
    ) -> InputSource:

        input_source = InputSource(
            project_id=project_id,
            input_type=payload.input_type.value,
            display_name=payload.display_name,
            description=payload.description,
            metadata_json=payload.metadata,
        )

        try:
            db.add(input_source)
            db.commit()
            db.refresh(input_source)
            return input_source

        except SQLAlchemyError:
            db.rollback()
            raise

    @staticmethod
    async def create_dump_upload(
        db: Session,
        project_id: str,
        upload: UploadFile,
        display_name: str | None = None,
        description: str | None = None,
    ) -> DumpUploadResponse:
        stored = await DumpService.save_upload(upload=upload, project_id=project_id)
        validation_dict = DumpService.validate_stored_dump(stored)
        validation = DumpValidationResult(**validation_dict)

        final_status = (
            InputStatus.PROCESSED.value
            if validation.is_valid
            else InputStatus.FAILED.value
        )

        metadata_payload = {
            "job_id": stored.job_id,
            "original_filename": upload.filename,
            "stored_filename": stored.safe_filename,
            "stored_path": str(stored.stored_path),
            "validation": validation.model_dump(),
        }

        input_source = InputSource(
            project_id=project_id,
            input_type=InputType.DATABASE_DUMP.value,
            display_name=display_name or stored.safe_filename,
            status=final_status,
            description=description,
            metadata_json=metadata_payload,
        )

        try:
            db.add(input_source)
            db.commit()
            db.refresh(input_source)
        except SQLAlchemyError:
            db.rollback()
            raise

        return DumpUploadResponse(
            job_id=stored.job_id,
            input_id=input_source.id,
            project_id=project_id,
            status=input_source.status,
            stored_filename=stored.safe_filename,
            validation=validation,
            input_record=InputRead.model_validate(input_source),
        )

    @staticmethod
    def get_input(
        db: Session,
        project_id: str,
        input_id: str,
    ) -> InputSource | None:

        statement = select(InputSource).where(
            InputSource.id == input_id,
            InputSource.project_id == project_id,
        )

        return db.scalar(statement)

    @staticmethod
    def list_inputs(
        db: Session,
        project_id: str,
        offset: int = 0,
        limit: int = 50,
    ) -> list[InputSource]:

        statement = (
            select(InputSource)
            .where(InputSource.project_id == project_id)
            .order_by(InputSource.created_at.desc())
            .offset(offset)
            .limit(limit)
        )

        return list(db.scalars(statement).all())