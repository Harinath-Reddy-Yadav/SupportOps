from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import PurePosixPath
import zipfile
from fastapi import HTTPException, UploadFile, status

from supportops.config import settings

CHUNK_SIZE = 20 * 1024 * 1024  # 20 MB

ALLOWED_ATTACHMENT_TYPES: dict[str, set[str]] = {
    ".png": {"image/png"},
    ".jpg": {"image/jpeg"},
    ".jpeg": {"image/jpeg"},
    ".gif": {"image/gif"},
    ".webp": {"image/webp"},
    ".pdf": {"application/pdf"},
    ".txt": {"text/plain"},
    ".csv": {"text/csv", "text/plain", "application/csv"},
    ".log": {"text/plain", "text/x-log"},
    ".md": {"text/markdown", "text/plain"},
    ".json": {"application/json", "text/plain"},
    ".docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
    ".doc": {"application/msword"},
    ".xlsx": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
    ".xls": {"application/vnd.ms-excel"},
}

TEXT_EXTENSIONS = {".txt", ".csv", ".log", ".md", ".json"}

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

BINARY_SIGNATURES: dict[str, tuple[tuple[bytes, ...], str]] = {
    ".png": ((b"\x89PNG\r\n\x1a\n",), "PNG"),
    ".jpg": ((b"\xff\xd8\xff",), "JPEG"),
    ".jpeg": ((b"\xff\xd8\xff",), "JPEG"),
    ".gif": ((b"GIF87a", b"GIF89a"), "GIF"),
    ".pdf": ((b"%PDF-",), "PDF"),
    ".doc": ((OLE2_MAGIC,), "DOC"),
    ".xls": ((OLE2_MAGIC,), "XLS"),
}

OOXML_REQUIRED_PREFIX: dict[str, str] = {
    ".docx": "word/",
    ".xlsx": "xl/",
}


@dataclass(frozen=True, slots=True)
class ValidatedFile:
    """Result of validating an uploaded file before writing to disk."""

    original_filename: str
    extension: str
    content_type: str
    content: bytes
    file_size: int


def sanitize_filename(filename: str | None) -> tuple[str, str]:
    """Validate and normalize an uploaded filename, returning (clean_name, extension)."""
    if not filename or not filename.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Filename is required.",
        )

    if "\x00" in filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename.",
        )

    # Strip any directory components regardless of client OS separator
    basename = filename.replace("\\", "/").split("/")[-1].strip()
    if not basename or basename in {".", ".."}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid filename.",
        )

    ext = PurePosixPath(basename).suffix.lower()
    if not ext or ext not in ALLOWED_ATTACHMENT_TYPES:
        allowed = ", ".join(sorted(ALLOWED_ATTACHMENT_TYPES))
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '{ext or 'none'}'. Allowed extensions: {allowed}",
        )

    if len(basename) > 255:
        stem = PurePosixPath(basename).stem[: 255 - len(ext)]
        basename = f"{stem}{ext}"

    return basename, ext


def validate_content_type(content_type: str | None, extension: str) -> str:
    """Verify the declared MIME type is permitted for the file's extension."""
    normalized = (content_type or "").split(";")[0].strip().lower()
    allowed_mimes = ALLOWED_ATTACHMENT_TYPES.get(extension, set())
    if normalized not in allowed_mimes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Content type '{normalized or 'unknown'}' is not allowed for '{extension}' files.",
        )
    return normalized


def _validate_ooxml_signature(content: bytes, extension: str) -> None:
    """Verify OOXML archive (.docx/.xlsx) is a valid ZIP containing expected Office entries."""
    required_prefix = OOXML_REQUIRED_PREFIX[extension]
    label = extension.lstrip(".").upper()
    if not content.startswith(b"PK\x03\x04"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File content does not match {label} signature.",
        )
    try:
        with zipfile.ZipFile(BytesIO(content)) as zf:
            names = set(zf.namelist())
    except zipfile.BadZipFile:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File content is not a valid {label} archive.",
        )

    if "[Content_Types].xml" not in names or not any(name.startswith(required_prefix) for name in names):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File content does not match {label} structure.",
        )


def validate_file_signature(content: bytes, extension: str) -> None:
    """Verify file magic bytes or UTF-8 text structure matches the file extension."""
    if extension in BINARY_SIGNATURES:
        prefixes, label = BINARY_SIGNATURES[extension]
        if not content.startswith(prefixes):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File content does not match {label} signature.",
            )
        return

    if extension == ".webp":
        if not (len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File content does not match WEBP signature.",
            )
        return

    if extension in OOXML_REQUIRED_PREFIX:
        _validate_ooxml_signature(content, extension)
        return

    if extension in TEXT_EXTENSIONS:
        if b"\x00" in content:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Binary content is not allowed in text files.")
        try:
            decoded = content.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Text file must be valid UTF-8.")

        if extension == ".json":
            try:
                json.loads(decoded)
            except json.JSONDecodeError:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON file content.")


async def validate_upload_file(
    file: UploadFile,
    max_size_bytes: int | None = None,
) -> ValidatedFile:
    """Validate filename, MIME type, size limit, and file signature for an uploaded file."""
    clean_name, ext = sanitize_filename(file.filename)
    normalized_mime = validate_content_type(file.content_type, ext)
    limit = max_size_bytes if max_size_bytes is not None else settings.max_file_size_bytes

    chunks: list[bytes] = []
    total_size = 0
    while True:
        chunk = await file.read(CHUNK_SIZE)
        if not chunk:
            break
        total_size += len(chunk)
        if total_size > limit:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"File size exceeds maximum allowed limit of {limit} bytes.",
            )
        chunks.append(chunk)

    if total_size == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )

    content = b"".join(chunks)
    validate_file_signature(content, ext)

    return ValidatedFile(
        original_filename=clean_name,
        extension=ext,
        content_type=normalized_mime,
        content=content,
        file_size=total_size,
    )
