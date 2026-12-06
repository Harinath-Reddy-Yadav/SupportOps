from io import BytesIO
from pathlib import Path
import zipfile
import pytest
from fastapi import HTTPException, UploadFile
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers

from supportops.attachment_utils import (
    delete_attachment_file,
    get_existing_attachment_path,
    resolve_attachment_path,
    save_attachment_file,
)
from supportops.config import settings
from supportops.filevalidation_utils import (
    sanitize_filename,
    validate_content_type,
    validate_file_signature,
    validate_upload_file,
)
from test.conftest import auth_header, create_admin_manually, create_user, login_user

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
PDF_BYTES = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"
OLE2_BYTES = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16


def _make_ooxml_bytes(entry_path: str) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(entry_path, "<root/>")
    return buf.getvalue()


def _make_upload_file(filename: str, content: bytes, content_type: str) -> UploadFile:
    return UploadFile(
        file=BytesIO(content),
        filename=filename,
        headers=Headers({"content-type": content_type}),
    )


# =========================================================================
# 1. File Validation Unit Tests
# =========================================================================

def test_sanitize_filename_strips_traversal_and_normalizes():
    clean, ext = sanitize_filename("../../secret/Screenshot.PNG")
    assert clean == "Screenshot.PNG"
    assert ext == ".png"


def test_sanitize_filename_rejects_disallowed_extension():
    with pytest.raises(HTTPException) as exc:
        sanitize_filename("malware.exe")
    assert exc.value.status_code == 400
    assert "Unsupported file type" in exc.value.detail


def test_validate_content_type_rejects_mismatch():
    with pytest.raises(HTTPException) as exc:
        validate_content_type("application/x-msdownload", ".png")
    assert exc.value.status_code == 400


def test_validate_file_signature_rejects_spoofed_png():
    with pytest.raises(HTTPException) as exc:
        validate_file_signature(b"not a real png", ".png")
    assert exc.value.status_code == 400
    assert "PNG signature" in exc.value.detail


def test_validate_office_file_signatures():
    docx_bytes = _make_ooxml_bytes("word/document.xml")
    xlsx_bytes = _make_ooxml_bytes("xl/workbook.xml")

    validate_file_signature(docx_bytes, ".docx")
    validate_file_signature(xlsx_bytes, ".xlsx")
    validate_file_signature(OLE2_BYTES, ".doc")
    validate_file_signature(OLE2_BYTES, ".xls")

    # Spoofed / mismatched Office formats must fail
    with pytest.raises(HTTPException) as bad_docx:
        validate_file_signature(xlsx_bytes, ".docx")
    assert bad_docx.value.status_code == 400
    assert "DOCX structure" in bad_docx.value.detail

    with pytest.raises(HTTPException) as bad_xlsx:
        validate_file_signature(b"PK\x03\x04corrupt", ".xlsx")
    assert bad_xlsx.value.status_code == 400

    with pytest.raises(HTTPException) as bad_doc:
        validate_file_signature(b"not a doc file", ".doc")
    assert bad_doc.value.status_code == 400
    assert "DOC signature" in bad_doc.value.detail

    with pytest.raises(HTTPException) as bad_xls:
        validate_file_signature(b"not an xls file", ".xls")
    assert bad_xls.value.status_code == 400
    assert "XLS signature" in bad_xls.value.detail


@pytest.mark.anyio
async def test_validate_upload_file_success_and_limits():
    valid_txt = _make_upload_file("error.log", b"2026-12-02 ERROR timeout", "text/plain; charset=utf-8")
    result = await validate_upload_file(valid_txt, max_size_bytes=1024)
    assert result.original_filename == "error.log"
    assert result.extension == ".log"
    assert result.content_type == "text/plain"
    assert result.file_size == len(b"2026-12-02 ERROR timeout")

    empty_file = _make_upload_file("empty.txt", b"", "text/plain")
    with pytest.raises(HTTPException) as empty_exc:
        await validate_upload_file(empty_file, max_size_bytes=1024)
    assert empty_exc.value.status_code == 400

    oversized = _make_upload_file("big.txt", b"a" * 200, "text/plain")
    with pytest.raises(HTTPException) as size_exc:
        await validate_upload_file(oversized, max_size_bytes=100)
    assert size_exc.value.status_code == 413


# =========================================================================
# 2. Attachment Storage Utility Unit Tests
# =========================================================================

@pytest.mark.anyio
async def test_save_get_and_delete_attachment_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))

    stored_name, rel_path = await save_attachment_file(ticket_id=42, extension=".png", content=PNG_BYTES)
    assert stored_name.endswith(".png")
    assert rel_path == f"ticket_42/{stored_name}"

    disk_path = await get_existing_attachment_path(rel_path)
    assert disk_path.read_bytes() == PNG_BYTES

    deleted = await delete_attachment_file(rel_path)
    assert deleted is True
    assert not disk_path.exists()

    with pytest.raises(HTTPException) as missing_exc:
        await get_existing_attachment_path(rel_path)
    assert missing_exc.value.status_code == 404


def test_resolve_attachment_path_blocks_traversal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    with pytest.raises(HTTPException) as exc:
        resolve_attachment_path("../../etc/passwd")
    assert exc.value.status_code == 400


# =========================================================================
# 3. FileRoutes Integration Tests (Upload, List, Download, Delete)
# =========================================================================

@pytest.mark.anyio
async def test_upload_list_download_and_delete_attachment_success(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))

    await create_user(client, username="file_requester", email="file_req@example.com")
    token = (await login_user(client, username="file_requester", password="password123"))["access_token"]
    headers = auth_header(token)

    tkt_res = await client.post("/api/v1/tickets", json={
        "title": "Screen Glitch",
        "description": "See attached screenshot",
        "category_id": 1,
        "priority_id": 1,
    }, headers=headers)
    assert tkt_res.status_code == 201
    ticket_id = tkt_res.json()["id"]

    # 1. Upload PNG attachment
    upload_res = await client.post(
        f"/api/v1/files/upload/{ticket_id}",
        files={"file": ("screenshot.png", PNG_BYTES, "image/png")},
        headers=headers,
    )
    assert upload_res.status_code == 201
    att_data = upload_res.json()
    att_id = att_data["id"]
    assert att_data["ticket_id"] == ticket_id
    assert att_data["original_filename"] == "screenshot.png"
    assert att_data["content_type"] == "image/png"
    assert att_data["file_size"] == len(PNG_BYTES)
    assert att_data["download_url"] == f"/api/v1/files/{att_id}/download"
    assert att_data["uploader"]["username"] == "file_requester"

    # 2. List attachments for ticket
    list_res = await client.get(f"/api/v1/files/ticket/{ticket_id}", headers=headers)
    assert list_res.status_code == 200
    assert len(list_res.json()) == 1
    assert list_res.json()[0]["id"] == att_id

    # 3. Ticket detail response includes attachments
    ticket_detail = await client.get(f"/api/v1/tickets/{ticket_id}", headers=headers)
    assert ticket_detail.status_code == 200
    assert len(ticket_detail.json()["attachments"]) == 1

    # 4. Download attachment
    dl_res = await client.get(f"/api/v1/files/{att_id}/download", headers=headers)
    assert dl_res.status_code == 200
    assert dl_res.content == PNG_BYTES

    # 5. Delete attachment
    del_res = await client.delete(f"/api/v1/files/{att_id}", headers=headers)
    assert del_res.status_code == 200
    assert del_res.json()["id"] == att_id
    assert not any(tmp_path.rglob("*.png"))

    # 6. Verify deleted attachment returns 404
    dl_after = await client.get(f"/api/v1/files/{att_id}/download", headers=headers)
    assert dl_after.status_code == 404


@pytest.mark.anyio
async def test_upload_file_validation_errors(
    client: AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(settings, "max_file_size_bytes", 100)

    await create_user(client, username="file_val_user", email="file_val@example.com")
    token = (await login_user(client, username="file_val_user", password="password123"))["access_token"]
    headers = auth_header(token)

    tkt_res = await client.post("/api/v1/tickets", json={
        "title": "Validation Test",
        "description": "Testing file validations",
        "category_id": 1,
        "priority_id": 1,
    }, headers=headers)
    ticket_id = tkt_res.json()["id"]

    # Invalid extension
    bad_ext = await client.post(
        f"/api/v1/files/upload/{ticket_id}",
        files={"file": ("script.sh", b"echo hi", "text/x-shellscript")},
        headers=headers,
    )
    assert bad_ext.status_code == 400

    # Oversized file
    too_big = await client.post(
        f"/api/v1/files/upload/{ticket_id}",
        files={"file": ("notes.txt", b"x" * 200, "text/plain")},
        headers=headers,
    )
    assert too_big.status_code == 413


@pytest.mark.anyio
async def test_attachment_permissions_and_admin_delete(
    client: AsyncClient,
    db_transaction: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path))

    await create_user(client, username="att_owner", email="att_owner@example.com")
    owner_token = (await login_user(client, username="att_owner", password="password123"))["access_token"]

    await create_user(client, username="att_stranger", email="att_stranger@example.com")
    stranger_token = (await login_user(client, username="att_stranger", password="password123"))["access_token"]

    admin = await create_admin_manually(db_transaction, username="att_admin", email="att_admin@supportops.com")
    admin_token = (await login_user(client, username=admin.username, password="password123"))["access_token"]

    tkt_res = await client.post("/api/v1/tickets", json={
        "title": "Private Attachment Ticket",
        "description": "Contains PDF",
        "category_id": 1,
        "priority_id": 1,
    }, headers=auth_header(owner_token))
    ticket_id = tkt_res.json()["id"]

    # Stranger cannot upload to owner's ticket
    stranger_up = await client.post(
        f"/api/v1/files/upload/{ticket_id}",
        files={"file": ("doc.pdf", PDF_BYTES, "application/pdf")},
        headers=auth_header(stranger_token),
    )
    assert stranger_up.status_code == 403

    # Owner uploads PDF
    owner_up = await client.post(
        f"/api/v1/files/upload/{ticket_id}",
        files={"file": ("doc.pdf", PDF_BYTES, "application/pdf")},
        headers=auth_header(owner_token),
    )
    assert owner_up.status_code == 201
    att_id = owner_up.json()["id"]

    # Stranger cannot list, download, or delete
    assert (await client.get(f"/api/v1/files/ticket/{ticket_id}", headers=auth_header(stranger_token))).status_code == 403
    assert (await client.get(f"/api/v1/files/{att_id}/download", headers=auth_header(stranger_token))).status_code == 403
    assert (await client.delete(f"/api/v1/files/{att_id}", headers=auth_header(stranger_token))).status_code == 403

    # Admin can delete attachment
    admin_del = await client.delete(f"/api/v1/files/{att_id}", headers=auth_header(admin_token))
    assert admin_del.status_code == 200
