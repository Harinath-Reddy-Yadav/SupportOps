from typing import Annotated
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from supportops.attachment_utils import (
    delete_attachment_file,
    get_existing_attachment_path,
    save_attachment_file,
)
from supportops.auth import CurrentUser
from supportops.constants import RoleEnum
from supportops.database import get_db
from supportops.filevalidation_utils import validate_upload_file
import supportops.models as models
from supportops.schemas import AttachmentDeleteResponse, AttachmentResponse

router = APIRouter()


def _is_admin(user: models.User) -> bool:
    return bool(user.role and user.role.name.lower() == RoleEnum.ADMIN.value)


def _authorize_ticket_access(ticket: models.Ticket, current_user: models.User) -> None:
    """Allow ticket requester, assignee, their direct manager, or admin to access ticket files."""
    if _is_admin(current_user):
        return
    if current_user.id in {ticket.requester_id, ticket.assignee_id}:
        return
    requester_mgr = ticket.requester.manager_id if ticket.requester else None
    assignee_mgr = ticket.assignee.manager_id if ticket.assignee else None
    if current_user.id in {requester_mgr, assignee_mgr}:
        return

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You are not authorized to access attachments for this ticket.",
    )


# ----------------- 1. Upload Attachment -----------------
@router.post(
    "/upload/{ticket_id}",
    response_model=AttachmentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload an attachment to a ticket",
)
async def upload_file(
    ticket_id: int,
    current_user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
    file: UploadFile = File(...),
):
    ticket = await db.get(models.Ticket, ticket_id)
    if not ticket:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )

    _authorize_ticket_access(ticket, current_user)
    validated = await validate_upload_file(file)
    stored_filename, relative_path = await save_attachment_file(
        ticket_id=ticket_id,
        extension=validated.extension,
        content=validated.content,
    )

    attachment = models.TicketAttachment(
        ticket_id=ticket_id,
        uploaded_by=current_user.id,
        original_filename=validated.original_filename,
        stored_filename=stored_filename,
        file_path=relative_path,
        content_type=validated.content_type,
        file_size=validated.file_size,
    )
    try:
        db.add(attachment)
        await db.commit()
        await db.refresh(attachment)
        return attachment
    except Exception:
        await db.rollback()
        await delete_attachment_file(relative_path)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save attachment.",
        )


# ----------------- 2. List Ticket Attachments -----------------
@router.get(
    "/ticket/{ticket_id}",
    response_model=list[AttachmentResponse],
    summary="List all attachments for a ticket",
)
async def get_ticket_attachments(
    ticket_id: int,
    current_user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
):
    ticket = await db.get(models.Ticket, ticket_id)
    if not ticket:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )

    _authorize_ticket_access(ticket, current_user)
    result = await db.execute(
        select(models.TicketAttachment)
        .where(models.TicketAttachment.ticket_id == ticket_id)
        .order_by(models.TicketAttachment.id.asc())
    )
    return result.scalars().all()


# ----------------- 3. Download Attachment -----------------
@router.get(
    "/{attachment_id}/download",
    summary="Download a ticket attachment",
)
async def download_file(
    attachment_id: int,
    current_user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
):
    attachment = await db.get(models.TicketAttachment, attachment_id)
    if not attachment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Attachment not found",
        )

    ticket = await db.get(models.Ticket, attachment.ticket_id)
    if not ticket:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found",
        )

    _authorize_ticket_access(ticket, current_user)
    file_path = await get_existing_attachment_path(attachment.file_path)
    return FileResponse(
        path=file_path,
        media_type=attachment.content_type,
        filename=attachment.original_filename,
    )


# ----------------- 4. Delete Attachment -----------------
@router.delete(
    "/{attachment_id}",
    response_model=AttachmentDeleteResponse,
    status_code=status.HTTP_200_OK,
    summary="Delete a ticket attachment",
)
async def delete_file(
    attachment_id: int,
    current_user: CurrentUser,
    db: Annotated[AsyncSession, Depends(get_db)],
):
    attachment = await db.get(models.TicketAttachment, attachment_id)
    if not attachment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Attachment not found",
        )

    if attachment.uploaded_by != current_user.id and not _is_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only delete attachments you uploaded.",
        )

    relative_path = attachment.file_path
    original_filename = attachment.original_filename
    try:
        await db.delete(attachment)
        await db.commit()
    except Exception:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete attachment.",
        )

    await delete_attachment_file(relative_path)
    return AttachmentDeleteResponse(
        message=f"Attachment '{original_filename}' deleted successfully",
        id=attachment_id,
    )
