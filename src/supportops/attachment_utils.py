import asyncio
from pathlib import Path
import uuid
from fastapi import HTTPException, status

from supportops.config import settings


def get_upload_root() -> Path:
    """Return the resolved root directory where ticket attachments are stored."""
    return Path(settings.upload_dir).resolve()


def resolve_attachment_path(relative_path: str) -> Path:
    """Resolve a stored relative attachment path and guard against directory traversal."""
    upload_root = get_upload_root()
    target_path = (upload_root / relative_path).resolve()
    if not target_path.is_relative_to(upload_root) or target_path == upload_root:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid attachment path.",
        )
    return target_path


def _write_bytes_sync(target_path: Path, content: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_bytes(content)


def _delete_file_sync(target_path: Path, upload_root: Path) -> bool:
    if not target_path.exists():
        return False
    target_path.unlink()
    parent = target_path.parent
    # Clean up empty ticket directory without removing the upload root
    if parent != upload_root and parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()
    return True


async def save_attachment_file(ticket_id: int, extension: str, content: bytes) -> tuple[str, str]:
    """Persist validated attachment bytes on disk and return (stored_filename, relative_path)."""
    stored_filename = f"{uuid.uuid4().hex}{extension}"
    relative_path = f"ticket_{ticket_id}/{stored_filename}"
    target_path = resolve_attachment_path(relative_path)
    await asyncio.to_thread(_write_bytes_sync, target_path, content)
    return stored_filename, relative_path


async def delete_attachment_file(relative_path: str) -> bool:
    """Delete an attachment file from disk if present."""
    upload_root = get_upload_root()
    target_path = resolve_attachment_path(relative_path)
    return await asyncio.to_thread(_delete_file_sync, target_path, upload_root)


async def get_existing_attachment_path(relative_path: str) -> Path:
    """Return the verified on-disk path for an attachment or raise 404 if missing."""
    target_path = resolve_attachment_path(relative_path)
    exists = await asyncio.to_thread(target_path.is_file)
    if not exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Attachment file not found on disk.",
        )
    return target_path
