"""NHIT portal APIs: attendance, security, toll, incidents, ITS, assets, integrations, backup, executive."""

import json
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete as sa_delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user, hash_password, require_roles, verify_password
from app.models.billing import PortalDocument
from app.models.enums import UserRole
from app.models.portal_ops import (
    AttendanceRecord,
    BackupJob,
    BcpItem,
    CivilAsset,
    DocumentApproval,
    DocumentVersion,
    DutyRoster,
    ExecutiveDrawing,
    ExecutiveSnapshot,
    HighwayIncident,
    IntegrationLink,
    ItsDevice,
    LeaveRequest,
    LoginHistory,
    Personnel,
    ResponseVehicle,
    TollDailyStat,
    TollPlaza,
    AuditLog,
)
from app.models.project import Project
from app.models.user import User
from app.services.audit import write_audit
from app.services.issue_service import notify_involved
from app.services.storage import save_upload

IST = ZoneInfo("Asia/Kolkata")


def _ist_now() -> datetime:
    return datetime.now(IST)


def _ist_today() -> date:
    return _ist_now().date()


def _ist_hm() -> str:
    return _ist_now().strftime("%H:%M")


router = APIRouter(prefix="/nhit", tags=["nhit-portal"])


def _orm_dict(obj: Any) -> dict:
    data = {c.name: getattr(obj, c.name) for c in obj.__table__.columns}
    for k, v in list(data.items()):
        if isinstance(v, Decimal):
            data[k] = float(v)
        elif isinstance(v, (datetime, date)):
            data[k] = v.isoformat()
    return data


# ---- schemas (local) ----
class IdNote(BaseModel):
    note: str | None = None
    signature_data: str | None = None


class PersonnelIn(BaseModel):
    employee_code: str
    full_name: str
    designation: str
    project_id: int | None = None
    discipline: str | None = None
    employer: str | None = None
    deployment_location: str | None = None
    phone: str | None = None
    joining_date: date | None = None
    id_valid_till: date | None = None
    certifications: str | None = None


class AttendanceIn(BaseModel):
    personnel_id: int
    work_date: date
    status: str = "present"
    in_time: str | None = None
    out_time: str | None = None
    working_hours: float | None = None
    latitude: float | None = None
    longitude: float | None = None
    biometric_verified: bool = False
    shift_name: str | None = None
    notes: str | None = None


class LeaveIn(BaseModel):
    personnel_id: int
    from_date: date
    to_date: date
    leave_type: str = "casual"
    reason: str | None = None


class RosterIn(BaseModel):
    personnel_id: int
    work_date: date
    shift_name: str
    location: str | None = None
    notes: str | None = None


class MfaSetup(BaseModel):
    pin: str = Field(min_length=4, max_length=8)
    enabled: bool = True


class TollPlazaIn(BaseModel):
    name: str
    project_id: int | None = None
    chainage: str | None = None
    lanes: int = 4
    has_etc: bool = True
    has_wim: bool = False
    tariff_notes: str | None = None
    revision_date: date | None = None


class TollStatIn(BaseModel):
    plaza_id: int
    stat_date: date
    total_traffic: int = 0
    fastag_pct: float = 0
    cash_pct: float = 0
    revenue: float = 0
    avg_lane_availability: float = 100
    peak_hour_traffic: int = 0
    avg_waiting_min: float = 0
    notes: str | None = None


class IncidentIn(BaseModel):
    category: str
    severity: str = "medium"
    description: str | None = None
    chainage: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    project_id: int | None = None
    response_vehicle: str | None = None
    source_1033: bool = False


class VehicleIn(BaseModel):
    vehicle_code: str
    vehicle_type: str = "patrol"
    project_id: int | None = None
    base_location: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    status: str = "available"


class ItsIn(BaseModel):
    system_type: str
    name: str
    project_id: int | None = None
    location: str | None = None
    status: str = "online"
    health_pct: float = 100
    firmware_version: str | None = None
    notes: str | None = None


class AssetIn(BaseModel):
    asset_code: str
    asset_type: str
    name: str
    project_id: int | None = None
    chainage_from: str | None = None
    chainage_to: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    condition: str = "good"
    last_inspection: date | None = None
    next_maintenance: date | None = None
    notes: str | None = None


class IntegrationIn(BaseModel):
    name: str
    system_code: str
    endpoint_url: str | None = None
    status: str = "configured"
    notes: str | None = None


class BackupIn(BaseModel):
    job_name: str
    backup_type: str = "incremental"
    schedule: str = "daily"
    location: str = "onsite"
    notes: str | None = None


class BcpIn(BaseModel):
    title: str
    category: str = "dr"
    owner: str | None = None
    status: str = "pending"
    due_date: date | None = None
    notes: str | None = None


class ExecutiveIn(BaseModel):
    stretch_name: str
    project_id: int | None = None
    key_features: str | None = None
    total_length_km: float | None = None
    physical_progress_pct: float = 0
    planned_expenditure: float = 0
    actual_expenditure: float = 0
    toll_plazas_count: int = 0
    avg_lane_availability: float = 100
    notes: str | None = None


class DocMetaUpdate(BaseModel):
    watermark_text: str | None = None
    classification: str | None = None
    signature_data: str | None = None


# ---- Document workflow ----
@router.get("/documents/pending-approvals")
async def pending_approvals(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    rows = (
        await db.execute(
            select(DocumentApproval).where(DocumentApproval.status == "pending").order_by(DocumentApproval.id.desc())
        )
    ).scalars().all()
    return [_orm_dict(r) for r in rows]


@router.post("/documents/{doc_id}/new-version")
async def new_document_version(
    doc_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT, UserRole.CONTRACTOR))],
    change_note: Annotated[str | None, Form()] = None,
    file: UploadFile = File(...),
):
    doc = (await db.execute(select(PortalDocument).where(PortalDocument.id == doc_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    if doc.checked_out_by_id and doc.checked_out_by_id != user.id and user.role != UserRole.ADMIN:
        raise HTTPException(400, "Document is checked out by another user")
    path = await save_upload(file, f"doc_v_{doc.category}")
    doc.current_version = int(doc.current_version or 1) + 1
    doc.file_path = path
    db.add(
        DocumentVersion(
            document_id=doc.id,
            version_no=doc.current_version,
            file_path=path,
            change_note=change_note,
            uploaded_by_id=user.id,
        )
    )
    await write_audit(db, actor_id=user.id, action="document_new_version", entity_type="document", entity_id=str(doc.id), detail=change_note)
    await db.commit()
    return _orm_dict(doc)


@router.get("/documents/{doc_id}/versions")
async def document_versions(
    doc_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(get_current_user)],
):
    rows = (
        await db.execute(
            select(DocumentVersion).where(DocumentVersion.document_id == doc_id).order_by(DocumentVersion.version_no.desc())
        )
    ).scalars().all()
    return [_orm_dict(r) for r in rows]


@router.post("/documents/{doc_id}/checkout")
async def checkout_document(
    doc_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT, UserRole.CONTRACTOR))],
):
    doc = (await db.execute(select(PortalDocument).where(PortalDocument.id == doc_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    if doc.checked_out_by_id and doc.checked_out_by_id != user.id:
        raise HTTPException(400, "Already checked out")
    doc.checked_out_by_id = user.id
    doc.checked_out_at = datetime.now(timezone.utc)
    await write_audit(db, actor_id=user.id, action="document_checkout", entity_type="document", entity_id=str(doc.id))
    await db.commit()
    return _orm_dict(doc)


@router.post("/documents/{doc_id}/checkin")
async def checkin_document(
    doc_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT, UserRole.CONTRACTOR))],
):
    doc = (await db.execute(select(PortalDocument).where(PortalDocument.id == doc_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    if doc.checked_out_by_id and doc.checked_out_by_id != user.id and user.role != UserRole.ADMIN:
        raise HTTPException(403, "Only checkout owner or admin can check in")
    doc.checked_out_by_id = None
    doc.checked_out_at = None
    await write_audit(db, actor_id=user.id, action="document_checkin", entity_type="document", entity_id=str(doc.id))
    await db.commit()
    return _orm_dict(doc)


@router.post("/documents/{doc_id}/request-approval")
async def request_approval(
    doc_id: int,
    body: IdNote,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.CONTRACTOR))],
):
    doc = (await db.execute(select(PortalDocument).where(PortalDocument.id == doc_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    doc.approval_status = "pending"
    db.add(
        DocumentApproval(
            document_id=doc.id,
            requested_by_id=user.id,
            status="pending",
            comment=body.note,
            signature_data=body.signature_data,
        )
    )
    await write_audit(db, actor_id=user.id, action="document_request_approval", entity_type="document", entity_id=str(doc.id))
    await notify_involved(
        db,
        "Document approval requested",
        f"{doc.title} — approval requested by {user.full_name}",
        project_id=doc.project_id,
        link=f"/documents?folder={doc.folder_id}&doc={doc.id}" if doc.folder_id else "/documents",
        actor=user,
        include_team=False,
    )
    await db.commit()
    return _orm_dict(doc)


@router.post("/documents/{doc_id}/decide-approval")
async def decide_approval(
    doc_id: int,
    body: IdNote,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
    approve: bool = True,
):
    doc = (await db.execute(select(PortalDocument).where(PortalDocument.id == doc_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    pending = (
        await db.execute(
            select(DocumentApproval)
            .where(DocumentApproval.document_id == doc_id, DocumentApproval.status == "pending")
            .order_by(DocumentApproval.id.desc())
        )
    ).scalars().first()
    if not pending:
        raise HTTPException(400, "No pending approval")
    pending.status = "approved" if approve else "rejected"
    pending.approver_id = user.id
    pending.comment = body.note
    pending.signature_data = body.signature_data or pending.signature_data
    pending.decided_at = datetime.now(timezone.utc)
    doc.approval_status = pending.status
    if body.signature_data:
        doc.signature_data = body.signature_data
    await write_audit(
        db,
        actor_id=user.id,
        action=f"document_{pending.status}",
        entity_type="document",
        entity_id=str(doc.id),
        detail=body.note,
    )
    await notify_involved(
        db,
        f"Document {pending.status}",
        f"{doc.title} {pending.status} by {user.full_name}" + (f": {body.note}" if body.note else "."),
        project_id=doc.project_id,
        extra_ids=[pending.requested_by_id, doc.uploaded_by_id],
        link=f"/documents?folder={doc.folder_id}&doc={doc.id}" if doc.folder_id else "/documents",
        actor=user,
        include_team=False,
    )
    await db.commit()
    return _orm_dict(doc)


@router.patch("/documents/{doc_id}/meta")
async def update_doc_meta(
    doc_id: int,
    body: DocMetaUpdate,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    doc = (await db.execute(select(PortalDocument).where(PortalDocument.id == doc_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    if body.watermark_text is not None:
        doc.watermark_text = body.watermark_text
    if body.classification is not None:
        doc.classification = body.classification
    if body.signature_data is not None:
        doc.signature_data = body.signature_data
    await write_audit(db, actor_id=user.id, action="document_meta_update", entity_type="document", entity_id=str(doc.id))
    await db.commit()
    return _orm_dict(doc)


@router.delete("/documents/{doc_id}")
async def delete_document(
    doc_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    """GMC Experts: delete a document with its versions and approval history."""
    doc = (await db.execute(select(PortalDocument).where(PortalDocument.id == doc_id))).scalar_one_or_none()
    if not doc:
        raise HTTPException(404, "Document not found")
    title = doc.title
    await db.execute(sa_delete(DocumentApproval).where(DocumentApproval.document_id == doc_id))
    await db.execute(sa_delete(DocumentVersion).where(DocumentVersion.document_id == doc_id))
    await db.delete(doc)
    await write_audit(db, actor_id=user.id, action="document_delete", entity_type="document", entity_id=str(doc_id), detail=title)
    await db.commit()
    return {"ok": True}


@router.post("/documents/{doc_id}/log-download")
async def log_download(
    doc_id: int,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    await write_audit(
        db,
        actor_id=user.id,
        action="document_download",
        entity_type="document",
        entity_id=str(doc_id),
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    return {"ok": True}


# ---- Security / MFA / audit ----
@router.get("/security/audit-logs")
async def audit_logs(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
    limit: int = 100,
):
    rows = (await db.execute(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit))).scalars().all()
    return [_orm_dict(r) for r in rows]


@router.get("/security/login-history")
async def login_history(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    limit: int = 50,
):
    stmt = select(LoginHistory).order_by(LoginHistory.id.desc()).limit(limit)
    if user.role != UserRole.ADMIN:
        stmt = stmt.where(LoginHistory.user_id == user.id)
    rows = (await db.execute(stmt)).scalars().all()
    return [_orm_dict(r) for r in rows]


@router.get("/security/me")
async def security_me(user: Annotated[User, Depends(get_current_user)]):
    return {
        "user_id": user.id,
        "email": user.email,
        "mfa_enabled": bool(user.mfa_enabled),
        "role": user.role.value,
        "encryption_policy": "TLS in transit; application secrets in env; AES recommended for at-rest DB",
        "sso_status": "configured_placeholder",
        "waf_status": "edge_placeholder",
    }


@router.post("/security/mfa")
async def setup_mfa(
    body: MfaSetup,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    user.mfa_enabled = body.enabled
    user.mfa_pin_hash = hash_password(body.pin) if body.enabled else None
    await write_audit(db, actor_id=user.id, action="mfa_setup", entity_type="user", entity_id=str(user.id))
    await db.commit()
    return {"mfa_enabled": user.mfa_enabled}


# ---- Attendance ----
@router.get("/personnel")
async def list_personnel(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    return [_orm_dict(r) for r in (await db.execute(select(Personnel).order_by(Personnel.id.desc()))).scalars().all()]


@router.post("/personnel", status_code=201)
async def create_personnel(
    body: PersonnelIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = Personnel(**body.model_dump())
    db.add(row)
    await write_audit(db, actor_id=user.id, action="personnel_create", entity_type="personnel", entity_id=body.employee_code)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


async def _attendance_rows(
    db: AsyncSession,
    user: User,
    *,
    project_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    gmc_only: bool = False,
    user_id: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Attendance rows with person details. Admin / NHIPMPL see everyone; others only themselves."""
    stmt = (
        select(AttendanceRecord)
        .order_by(AttendanceRecord.work_date.desc(), AttendanceRecord.id.desc())
        .limit(limit)
    )
    if date_from is not None:
        stmt = stmt.where(AttendanceRecord.work_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(AttendanceRecord.work_date <= date_to)
    if gmc_only:
        stmt = stmt.where(
            AttendanceRecord.personnel_id.in_(
                select(Personnel.id).where(Personnel.designation == UserRole.SURVEYOR.value)
            )
        )
    if user_id is not None:
        stmt = stmt.where(
            AttendanceRecord.personnel_id.in_(
                select(Personnel.id).where(Personnel.employee_code == f"USER-{user_id}")
            )
        )
    if project_id is not None:
        pids = (
            await db.execute(select(Personnel.id).where(Personnel.project_id == project_id))
        ).scalars().all()
        stmt = stmt.where(AttendanceRecord.personnel_id.in_(pids or [-1]))
    if user.role not in (UserRole.GOVERNMENT, UserRole.ADMIN):
        mine = (
            await db.execute(select(Personnel.id).where(Personnel.employee_code == f"USER-{user.id}"))
        ).scalars().all()
        if mine:
            stmt = stmt.where(AttendanceRecord.personnel_id.in_(mine))
        elif user.role != UserRole.ADMIN:
            return []
    records = list((await db.execute(stmt)).scalars().all())
    people = {
        p.id: p
        for p in (
            await db.execute(
                select(Personnel).where(
                    Personnel.id.in_([r.personnel_id for r in records] or [-1])
                )
            )
        ).scalars().all()
    }
    out: list[dict[str, Any]] = []
    for r in records:
        row = _orm_dict(r)
        person = people.get(r.personnel_id)
        row["personnel_name"] = person.full_name if person else None
        row["personnel_designation"] = person.designation if person else None
        row["personnel_code"] = person.employee_code if person else None
        out.append(row)
    return out


@router.get("/attendance")
async def list_attendance(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.GOVERNMENT, UserRole.CONTRACTOR, UserRole.SURVEYOR, UserRole.ADMIN))],
    project_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    gmc_only: bool = False,
    user_id: int | None = None,
):
    ranged = date_from is not None or date_to is not None
    return await _attendance_rows(
        db, user, project_id=project_id, date_from=date_from, date_to=date_to,
        gmc_only=gmc_only, user_id=user_id, limit=5000 if ranged else 200,
    )


@router.get("/attendance/gmc-representatives")
async def gmc_representatives(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    """GMC representative (surveyor) accounts, for the attendance filter and add form."""
    rows = (
        await db.execute(
            select(User).where(User.role == UserRole.SURVEYOR).order_by(User.full_name)
        )
    ).scalars().all()
    return [{"id": u.id, "full_name": u.full_name, "email": u.email, "is_active": u.is_active} for u in rows]


def _hours(in_time: str | None, out_time: str | None) -> float | None:
    if not in_time or not out_time:
        return None
    try:
        ih, im = map(int, in_time.split(":")[:2])
        oh, om = map(int, out_time.split(":")[:2])
    except ValueError:
        return None
    return round(max(0, (oh * 60 + om - ih * 60 - im) / 60), 2)


def _clean_time(v: str | None) -> str | None:
    v = (v or "").strip()
    if not v:
        return None
    try:
        h, m = map(int, v.split(":")[:2])
    except ValueError:
        raise HTTPException(400, f"Time must be HH:MM, got {v!r}")
    if not (0 <= h < 24 and 0 <= m < 60):
        raise HTTPException(400, f"Time must be HH:MM, got {v!r}")
    return f"{h:02d}:{m:02d}"


_ATT_STATUSES = {"present", "absent", "leave", "half_day", "holiday", "on_tour"}
_PUNCH_BITS = ("selfie=", "tz=", "punch=")
_EDIT_STAMP = "Edited by GMC MIS Expert"


def _note_parts(notes: str | None) -> list[str]:
    return [p.strip() for p in (notes or "").split(" | ") if p.strip()]


def _xl_text(v: str) -> str:
    """Text that starts like a formula must stay text in Excel."""
    return f"'{v}" if v[:1] in ("=", "+", "-", "@") else v


class GmcAttendanceIn(BaseModel):
    user_id: int
    work_date: date
    status: str = "present"
    in_time: str | None = None
    out_time: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    out_latitude: float | None = Field(default=None, ge=-90, le=90)
    out_longitude: float | None = Field(default=None, ge=-180, le=180)
    notes: str | None = None


class AttendanceEdit(BaseModel):
    work_date: date | None = None
    status: str | None = None
    in_time: str | None = None
    out_time: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    out_latitude: float | None = Field(default=None, ge=-90, le=90)
    out_longitude: float | None = Field(default=None, ge=-180, le=180)
    notes: str | None = None


def _check_gps(row: AttendanceRecord) -> None:
    for lat, lng in ((row.latitude, row.longitude), (row.out_latitude, row.out_longitude)):
        if (lat is None) != (lng is None):
            raise HTTPException(400, "GPS location needs both latitude and longitude")


@router.post("/attendance/gmc", status_code=201)
async def add_gmc_attendance(
    body: GmcAttendanceIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    """GMC MIS Expert adds a day's attendance for a GMC representative."""
    rep = (await db.execute(select(User).where(User.id == body.user_id))).scalar_one_or_none()
    if not rep or rep.role != UserRole.SURVEYOR:
        raise HTTPException(404, "GMC representative not found")
    status_value = (body.status or "present").strip().lower()
    if status_value not in _ATT_STATUSES:
        raise HTTPException(400, "Unknown attendance status")
    code = f"USER-{rep.id}"
    person = (await db.execute(select(Personnel).where(Personnel.employee_code == code))).scalar_one_or_none()
    if not person:
        person = Personnel(
            employee_code=code,
            full_name=rep.full_name,
            designation=UserRole.SURVEYOR.value,
            employer="GMC",
            is_active=True,
        )
        db.add(person)
        await db.flush()
    existing = (
        await db.execute(
            select(AttendanceRecord).where(
                AttendanceRecord.personnel_id == person.id, AttendanceRecord.work_date == body.work_date
            )
        )
    ).scalars().first()
    if existing:
        raise HTTPException(400, f"{rep.full_name} already has attendance on {body.work_date.isoformat()}; edit that row instead")
    in_t, out_t = _clean_time(body.in_time), _clean_time(body.out_time)
    row = AttendanceRecord(
        personnel_id=person.id,
        work_date=body.work_date,
        status=status_value,
        in_time=in_t,
        out_time=out_t,
        working_hours=_hours(in_t, out_t),
        latitude=body.latitude,
        longitude=body.longitude,
        out_latitude=body.out_latitude,
        out_longitude=body.out_longitude,
        biometric_verified=False,
        shift_name="General",
        notes=" | ".join(x for x in [f"Added by GMC MIS Expert ({user.full_name})", (body.notes or "").strip()] if x),
    )
    _check_gps(row)
    db.add(row)
    await write_audit(db, actor_id=user.id, action="attendance_add", entity_type="attendance", entity_id=str(person.id))
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.put("/attendance/{record_id}")
async def edit_attendance(
    record_id: int,
    body: AttendanceEdit,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    """GMC MIS Expert corrects an attendance row (date, status, in / out time, note)."""
    row = (await db.execute(select(AttendanceRecord).where(AttendanceRecord.id == record_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Attendance record not found")
    data = body.model_dump(exclude_unset=True)
    if "status" in data and data["status"] is not None:
        s = data["status"].strip().lower()
        if s not in _ATT_STATUSES:
            raise HTTPException(400, "Unknown attendance status")
        row.status = s
    if data.get("work_date") is not None and data["work_date"] != row.work_date:
        clash = (
            await db.execute(
                select(AttendanceRecord.id).where(
                    AttendanceRecord.personnel_id == row.personnel_id,
                    AttendanceRecord.work_date == data["work_date"],
                    AttendanceRecord.id != row.id,
                )
            )
        ).first()
        if clash:
            raise HTTPException(400, "This person already has attendance on that date")
        row.work_date = data["work_date"]
    if "in_time" in data:
        row.in_time = _clean_time(data["in_time"])
    if "out_time" in data:
        row.out_time = _clean_time(data["out_time"])
    row.working_hours = _hours(row.in_time, row.out_time)
    for field in ("latitude", "longitude", "out_latitude", "out_longitude"):
        if field in data:
            setattr(row, field, data[field])
    _check_gps(row)
    # Keep the original punch evidence (selfie reference) and show who corrected the row.
    old = _note_parts(row.notes)
    evidence = [p for p in old if p.startswith(_PUNCH_BITS)]
    visible = _note_parts(data["notes"]) if "notes" in data else old
    visible = [p for p in visible if not p.startswith((*_PUNCH_BITS, _EDIT_STAMP))]
    stamp = f"{_EDIT_STAMP} ({user.full_name}) {_ist_now().strftime('%d-%m-%Y %H:%M')}"
    row.notes = " | ".join([*visible, *evidence, stamp])
    await write_audit(db, actor_id=user.id, action="attendance_edit", entity_type="attendance", entity_id=str(row.id))
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.get("/attendance/export.xlsx")
async def export_attendance_excel(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT, UserRole.SURVEYOR))],
    date_from: date | None = None,
    date_to: date | None = None,
    gmc_only: bool = True,
    user_id: int | None = None,
):
    """Excel of GMC representative attendance. A GMC representative gets only their own rows."""
    from io import BytesIO

    from fastapi.responses import StreamingResponse
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    if user.role == UserRole.SURVEYOR:
        user_id = user.id
    rows = await _attendance_rows(
        db, user, date_from=date_from, date_to=date_to, gmc_only=gmc_only, user_id=user_id, limit=20000
    )
    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance"
    period = (
        f"{date_from.strftime('%d-%m-%Y') if date_from else 'start'} to "
        f"{date_to.strftime('%d-%m-%Y') if date_to else 'today'}"
    )
    ws.append(["GMC representative attendance register"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([f"Period: {period}", "", "", f"Generated: {_ist_now().strftime('%d-%m-%Y %H:%M')} IST"])
    ws.append([])
    headers = ["Date", "Day", "Name", "Status", "In (IST)", "Out (IST)", "Hours", "In GPS", "Out GPS", "Selfie", "Notes"]
    ws.append(headers)
    for c in ws[4]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0B2A43")
        c.alignment = Alignment(vertical="center")
    present = 0
    for r in sorted(rows, key=lambda x: (x["work_date"], x.get("personnel_name") or "")):
        d = date.fromisoformat(r["work_date"])
        if r.get("status") == "present":
            present += 1
        notes = " | ".join(p for p in _note_parts(r.get("notes")) if not p.startswith(_PUNCH_BITS))
        ws.append([
            d.strftime("%d-%m-%Y"),
            d.strftime("%a"),
            _xl_text(r.get("personnel_name") or f"#{r['personnel_id']}"),
            (r.get("status") or "").replace("_", " ").title(),
            r.get("in_time") or "",
            r.get("out_time") or "",
            r.get("working_hours") if r.get("working_hours") is not None else "",
            f"{r['latitude']}, {r['longitude']}" if r.get("latitude") is not None else "",
            f"{r['out_latitude']}, {r['out_longitude']}" if r.get("out_latitude") is not None else "",
            "Yes" if r.get("biometric_verified") else "No",
            _xl_text(notes),
        ])
    ws.append([])
    ws.append(["Total rows", len(rows), "", "Present", present])
    for col, w in zip("ABCDEFGHIJK", (12, 6, 28, 12, 10, 10, 8, 24, 24, 8, 50)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A5"
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f"gmc_attendance_{(date_from or _ist_today()).isoformat()}.xlsx"
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.post("/attendance/punch", status_code=201)
async def punch_attendance(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.CONTRACTOR, UserRole.SURVEYOR, UserRole.ADMIN, UserRole.GOVERNMENT))],
    project_id: int | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    status_value: str = "present",
    punch_type: str = "in",
    selfie_note: str | None = None,
):
    code = f"USER-{user.id}"
    person = (await db.execute(select(Personnel).where(Personnel.employee_code == code))).scalar_one_or_none()
    if not person:
        person = Personnel(
            employee_code=code,
            full_name=user.full_name,
            designation=user.role.value if hasattr(user.role, "value") else str(user.role),
            project_id=project_id,
            employer="Mobile app",
            is_active=True,
        )
        db.add(person)
        await db.flush()
    now_ist = _ist_now()
    time_str = now_ist.strftime("%H:%M")
    note_bits = ["Punched from mobile app", "tz=Asia/Kolkata"]
    if punch_type:
        note_bits.append(f"punch={punch_type}")
    if selfie_note:
        note_bits.append(f"selfie={selfie_note[:400]}")

    today = now_ist.date()
    existing = (
        await db.execute(
            select(AttendanceRecord)
            .where(AttendanceRecord.personnel_id == person.id, AttendanceRecord.work_date == today)
            .order_by(AttendanceRecord.id.desc())
        )
    ).scalars().first()

    kind = (punch_type or "in").strip().lower()
    if kind == "in":
        if existing and existing.in_time:
            raise HTTPException(status_code=400, detail="Already punched in today")
        if existing and not existing.in_time:
            existing.in_time = time_str
            existing.status = status_value
            if latitude is not None:
                existing.latitude = latitude
            if longitude is not None:
                existing.longitude = longitude
            existing.notes = " | ".join(note_bits)
            existing.biometric_verified = bool(selfie_note)
            row = existing
        else:
            row = AttendanceRecord(
                personnel_id=person.id,
                work_date=today,
                status=status_value,
                in_time=time_str,
                latitude=latitude,
                longitude=longitude,
                biometric_verified=bool(selfie_note),
                shift_name="General",
                notes=" | ".join(note_bits),
            )
            db.add(row)
    elif kind == "out":
        if not existing or not existing.in_time:
            raise HTTPException(status_code=400, detail="Punch in first before punch out")
        if existing.out_time:
            raise HTTPException(status_code=400, detail="Already punched out today")
        existing.out_time = time_str
        if latitude is not None:
            existing.out_latitude = latitude
        if longitude is not None:
            existing.out_longitude = longitude
        existing.notes = " | ".join(note_bits)
        existing.biometric_verified = existing.biometric_verified or bool(selfie_note)
        try:
            ih, im = map(int, existing.in_time.split(":")[:2])
            oh, om = map(int, time_str.split(":")[:2])
            existing.working_hours = max(0, (oh * 60 + om - ih * 60 - im) / 60)
        except ValueError:
            pass
        row = existing
    else:
        raise HTTPException(status_code=400, detail="punch_type must be in or out")

    await write_audit(db, actor_id=user.id, action="attendance_punch", entity_type="attendance", entity_id=str(person.id))
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.get("/attendance/today")
async def attendance_today(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.CONTRACTOR, UserRole.SURVEYOR, UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    code = f"USER-{user.id}"
    person = (await db.execute(select(Personnel).where(Personnel.employee_code == code))).scalar_one_or_none()
    if not person:
        return None
    row = (
        await db.execute(
            select(AttendanceRecord)
            .where(AttendanceRecord.personnel_id == person.id, AttendanceRecord.work_date == _ist_today())
            .order_by(AttendanceRecord.id.desc())
        )
    ).scalars().first()
    return _orm_dict(row) if row else None


@router.post("/attendance", status_code=201)
async def mark_attendance(
    body: AttendanceIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.CONTRACTOR, UserRole.SURVEYOR))],
):
    row = AttendanceRecord(**body.model_dump())
    db.add(row)
    await write_audit(db, actor_id=user.id, action="attendance_mark", entity_type="attendance", entity_id=str(body.personnel_id))
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.get("/leaves")
async def list_leaves(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    return [_orm_dict(r) for r in (await db.execute(select(LeaveRequest).order_by(LeaveRequest.id.desc()))).scalars().all()]


@router.post("/leaves", status_code=201)
async def create_leave(
    body: LeaveIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = LeaveRequest(**body.model_dump())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.post("/leaves/{leave_id}/decide")
async def decide_leave(
    leave_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    approve: bool = True,
):
    row = (await db.execute(select(LeaveRequest).where(LeaveRequest.id == leave_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Leave not found")
    row.status = "approved" if approve else "rejected"
    await write_audit(db, actor_id=user.id, action=f"leave_{row.status}", entity_type="leave", entity_id=str(leave_id))
    await db.commit()
    return _orm_dict(row)


@router.get("/rosters")
async def list_rosters(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    return [_orm_dict(r) for r in (await db.execute(select(DutyRoster).order_by(DutyRoster.id.desc()))).scalars().all()]


@router.post("/rosters", status_code=201)
async def create_roster(
    body: RosterIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = DutyRoster(**body.model_dump())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.get("/attendance/summary")
async def attendance_summary(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    total = (await db.execute(select(func.count(Personnel.id)).where(Personnel.is_active.is_(True)))).scalar_one()
    present = (
        await db.execute(
            select(func.count(AttendanceRecord.id)).where(
                AttendanceRecord.work_date == _ist_today(), AttendanceRecord.status == "present"
            )
        )
    ).scalar_one()
    pending_leave = (
        await db.execute(select(func.count(LeaveRequest.id)).where(LeaveRequest.status == "pending"))
    ).scalar_one()
    return {"active_personnel": total, "present_today": present, "pending_leaves": pending_leave}


# ---- Toll ----
@router.get("/toll/plazas")
async def list_plazas(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    return [_orm_dict(r) for r in (await db.execute(select(TollPlaza).order_by(TollPlaza.id.desc()))).scalars().all()]


@router.post("/toll/plazas", status_code=201)
async def create_plaza(
    body: TollPlazaIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = TollPlaza(**body.model_dump())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


class TollPlazaPatch(BaseModel):
    name: str | None = None
    project_id: int | None = None
    chainage: str | None = None
    lanes: int | None = None
    has_etc: bool | None = None
    has_wim: bool | None = None
    tariff_notes: str | None = None
    revision_date: date | None = None


@router.patch("/toll/plazas/{plaza_id}")
async def update_plaza(
    plaza_id: int,
    body: TollPlazaPatch,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    """GMC Experts: update a plaza, e.g. its tariff after a revision."""
    row = (await db.execute(select(TollPlaza).where(TollPlaza.id == plaza_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Toll plaza not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(row, k, v)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.delete("/toll/plazas/{plaza_id}")
async def delete_plaza(
    plaza_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    """GMC Experts: delete a toll plaza with its daily figures and its report data."""
    from sqlalchemy import text

    row = (await db.execute(select(TollPlaza).where(TollPlaza.id == plaza_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Toll plaza not found")
    await db.execute(text("DELETE FROM toll_daily_stats WHERE plaza_id = :i"), {"i": plaza_id})
    for section in ("tms", "atms"):
        await db.execute(
            text("DELETE FROM toll_perf_rows WHERE report_type LIKE :k"), {"k": f"{section}:{plaza_id}:%"}
        )
        await db.execute(
            text("DELETE FROM toll_perf_notes WHERE note_key LIKE :k"), {"k": f"{section}:{plaza_id}:%"}
        )
    await db.delete(row)
    await db.commit()
    return {"ok": True}


CORRIDOR_DDL = (
    "CREATE TABLE IF NOT EXISTS corridor_points ("
    "corridor_key VARCHAR(128) PRIMARY KEY, points TEXT NOT NULL, updated_by VARCHAR(255), "
    "updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
)


@router.get("/corridor-points")
async def get_corridor_points(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(get_current_user)],
):
    """Chainage points edited by GMC Experts, per package corridor (overrides the defaults)."""
    import json as _json

    from sqlalchemy import text

    await db.execute(text(CORRIDOR_DDL))
    rows = (await db.execute(text("SELECT corridor_key, points FROM corridor_points"))).all()
    await db.commit()
    return {k: _json.loads(v) for k, v in rows}


class CorridorPointIn(BaseModel):
    label: str
    nh: str
    ch: float
    kind: str = "work"


@router.put("/corridor-points/{corridor_key}")
async def save_corridor_points(
    corridor_key: str,
    body: list[CorridorPointIn],
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    import json as _json

    from sqlalchemy import text

    points = [
        {"label": p.label.strip()[:80] or "Point", "nh": p.nh.strip()[:16], "ch": round(p.ch, 3),
         "kind": p.kind if p.kind in ("start", "end", "toll", "work") else "work"}
        for p in body
    ]
    points.sort(key=lambda p: (p["nh"], p["ch"]))
    await db.execute(text(CORRIDOR_DDL))
    await db.execute(
        text(
            "INSERT INTO corridor_points (corridor_key, points, updated_by) VALUES (:k, :p, :u) "
            "ON CONFLICT (corridor_key) DO UPDATE SET points = :p, updated_by = :u, updated_at = now()"
        ),
        {"k": corridor_key[:128], "p": _json.dumps(points), "u": user.full_name},
    )
    await db.commit()
    return points


@router.delete("/corridor-points/{corridor_key}")
async def reset_corridor_points(
    corridor_key: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    from sqlalchemy import text

    await db.execute(text(CORRIDOR_DDL))
    await db.execute(text("DELETE FROM corridor_points WHERE corridor_key = :k"), {"k": corridor_key})
    await db.commit()
    return {"ok": True}


ATMS_PROGRESS_DDL = (
    "CREATE TABLE IF NOT EXISTS atms_progress ("
    "project_id INTEGER PRIMARY KEY, title TEXT, headers TEXT, rows TEXT NOT NULL, "
    "updated_by VARCHAR(255), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
)
ATMS_DAILY_DDL = (
    "CREATE TABLE IF NOT EXISTS atms_progress_daily ("
    "project_id INTEGER NOT NULL, report_date DATE NOT NULL, title TEXT, headers TEXT, rows TEXT NOT NULL, "
    "source_name VARCHAR(255), updated_by VARCHAR(255), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
    "PRIMARY KEY (project_id, report_date))"
)


async def _atms_tables(db: AsyncSession) -> None:
    """Daily ATMS reports; the single tracker kept before daily reports becomes that day's report."""
    from sqlalchemy import text

    from app.services.atms_progress import find_date

    await db.execute(text(ATMS_PROGRESS_DDL))
    await db.execute(text(ATMS_DAILY_DDL))
    old = (await db.execute(text("SELECT project_id, title, headers, rows, updated_by, updated_at FROM atms_progress"))).all()
    for pid, title, headers, rows, by, at in old:
        day = find_date(title or "") or (at.date() if at else date.today())
        await db.execute(
            text(
                "INSERT INTO atms_progress_daily (project_id, report_date, title, headers, rows, updated_by, updated_at) "
                "VALUES (:p, :d, :t, :h, :r, :u, :a) ON CONFLICT DO NOTHING"
            ),
            {"p": pid, "d": day, "t": title, "h": headers, "r": rows, "u": by, "a": at},
        )
    if old:
        await db.execute(text("DELETE FROM atms_progress"))


def _parse_day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Date must be YYYY-MM-DD") from exc


@router.get("/atms-progress/dates")
async def atms_progress_dates(
    project_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(get_current_user)],
):
    """Days that have an ATMS daily report for a package, newest first."""
    from sqlalchemy import text

    await _atms_tables(db)
    rows = (
        await db.execute(
            text("SELECT report_date FROM atms_progress_daily WHERE project_id = :p ORDER BY report_date DESC"),
            {"p": project_id},
        )
    ).all()
    await db.commit()
    return [r[0].isoformat() for r in rows]


@router.get("/atms-progress")
async def get_atms_progress(
    project_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(get_current_user)],
    day: str | None = None,
):
    """The ATMS daily report of a package for one day (latest day if none given)."""
    import json as _json

    from sqlalchemy import text

    await _atms_tables(db)
    wanted = _parse_day(day)
    sql = (
        "SELECT report_date, title, headers, rows, updated_by, updated_at, source_name FROM atms_progress_daily "
        "WHERE project_id = :p " + ("AND report_date = :d " if wanted else "") + "ORDER BY report_date DESC LIMIT 1"
    )
    row = (await db.execute(text(sql), {"p": project_id, "d": wanted} if wanted else {"p": project_id})).first()
    await db.commit()
    if not row:
        return None
    return {
        "project_id": project_id,
        "report_date": row[0].isoformat(),
        "title": row[1] or "",
        "headers": _json.loads(row[2] or "[]"),
        "rows": _json.loads(row[3] or "[]"),
        "updated_by": row[4],
        "updated_at": row[5].isoformat() if row[5] else None,
        "source_name": row[6],
    }


async def _save_atms(db: AsyncSession, project_id: int, day: date, data: dict, user: User, source: str | None) -> dict:
    import json as _json

    from sqlalchemy import text

    await _atms_tables(db)
    await db.execute(
        text(
            "INSERT INTO atms_progress_daily (project_id, report_date, title, headers, rows, source_name, updated_by) "
            "VALUES (:p, :d, :t, :h, :r, :s, :u) ON CONFLICT (project_id, report_date) DO UPDATE SET "
            "title = :t, headers = :h, rows = :r, source_name = COALESCE(:s, atms_progress_daily.source_name), "
            "updated_by = :u, updated_at = now()"
        ),
        {
            "p": project_id,
            "d": day,
            "t": data.get("title") or "",
            "h": _json.dumps(data.get("headers") or []),
            "r": _json.dumps(data.get("rows") or []),
            "s": source,
            "u": user.full_name,
        },
    )
    await db.commit()
    return await get_atms_progress(project_id, db, user, day.isoformat())


@router.post("/atms-progress/import")
async def import_atms_progress(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    project_id: Annotated[int, Form()],
    file: UploadFile = File(...),
    report_date: Annotated[str | None, Form()] = None,
):
    """GMC Experts: upload a day's ATMS Project Status workbook for a package. The day is the one
    chosen on the page, else the date in the sheet title ("upto 20.11.2026"), else today. The
    newest sheet in the workbook is used. Uploading again for the same day replaces that day."""
    import asyncio

    from app.services.atms_progress import read_atms_progress

    if not (file.filename or "").lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="Upload the ATMS Project Status Excel file (.xlsx)")
    content = await file.read()
    try:
        data = await asyncio.to_thread(read_atms_progress, content)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Could not read the workbook: {exc}") from exc
    if not data["rows"]:
        raise HTTPException(status_code=400, detail="No rows found under the header row")
    day = _parse_day(report_date) or data.get("sheet_date") or date.today()
    out = await _save_atms(db, project_id, day, data, user, (file.filename or "")[:255])
    out["sheet"] = data.get("sheet")
    return out


class AtmsProgressIn(BaseModel):
    title: str = ""
    headers: list[str] = []
    rows: list[dict]


@router.put("/atms-progress/{project_id}")
async def save_atms_progress(
    project_id: int,
    body: AtmsProgressIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    day: str | None = None,
):
    """GMC Experts: save edits to a day's report (completed quantities, target dates, remarks, title)."""
    return await _save_atms(db, project_id, _parse_day(day) or date.today(), body.model_dump(), user, None)


@router.delete("/atms-progress/{project_id}")
async def delete_atms_progress(
    project_id: int,
    day: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    """GMC Experts: remove one day's report (e.g. uploaded for the wrong date)."""
    from sqlalchemy import text

    await _atms_tables(db)
    await db.execute(
        text("DELETE FROM atms_progress_daily WHERE project_id = :p AND report_date = :d"),
        {"p": project_id, "d": _parse_day(day)},
    )
    await db.commit()
    return {"ok": True}


@router.delete("/toll/stats/{stat_id}")
async def delete_toll_stat(
    stat_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = (await db.execute(select(TollDailyStat).where(TollDailyStat.id == stat_id))).scalar_one_or_none()
    if row:
        await db.delete(row)
        await db.commit()
    return {"ok": True}


@router.get("/toll/stats")
async def list_toll_stats(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    return [_orm_dict(r) for r in (await db.execute(select(TollDailyStat).order_by(TollDailyStat.id.desc()).limit(200))).scalars().all()]


@router.post("/toll/stats", status_code=201)
async def create_toll_stat(
    body: TollStatIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    data = body.model_dump()
    data["revenue"] = Decimal(str(data["revenue"]))
    row = TollDailyStat(**data)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.get("/toll/dashboard")
async def toll_dashboard(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    plazas = (await db.execute(select(func.count(TollPlaza.id)))).scalar_one()
    traffic = (await db.execute(select(func.coalesce(func.sum(TollDailyStat.total_traffic), 0)))).scalar_one()
    revenue = (await db.execute(select(func.coalesce(func.sum(TollDailyStat.revenue), 0)))).scalar_one()
    avg_fastag = (await db.execute(select(func.coalesce(func.avg(TollDailyStat.fastag_pct), 0)))).scalar_one()
    return {
        "plazas": plazas,
        "total_traffic": int(traffic or 0),
        "total_revenue": float(revenue or 0),
        "avg_fastag_pct": float(avg_fastag or 0),
    }


# ---- Incidents / route ops ----
@router.get("/incidents")
async def list_incidents(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    return [_orm_dict(r) for r in (await db.execute(select(HighwayIncident).order_by(HighwayIncident.id.desc()))).scalars().all()]


@router.post("/incidents", status_code=201)
async def create_incident(
    body: IncidentIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT, UserRole.CONTRACTOR))],
):
    count = (await db.execute(select(func.count(HighwayIncident.id)))).scalar_one() + 1
    row = HighwayIncident(
        **body.model_dump(),
        incident_code=f"INC-{date.today().strftime('%Y%m%d')}-{count:04d}",
        created_by_id=user.id,
        detected_at=datetime.now(timezone.utc),
    )
    db.add(row)
    await write_audit(db, actor_id=user.id, action="incident_create", entity_type="incident", entity_id=row.incident_code)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.post("/incidents/{incident_id}/respond")
async def respond_incident(
    incident_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
    vehicle: str | None = None,
):
    row = (await db.execute(select(HighwayIncident).where(HighwayIncident.id == incident_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Incident not found")
    row.response_at = datetime.now(timezone.utc)
    if vehicle:
        row.response_vehicle = vehicle
    await db.commit()
    return _orm_dict(row)


@router.post("/incidents/{incident_id}/clear")
async def clear_incident(
    incident_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    row = (await db.execute(select(HighwayIncident).where(HighwayIncident.id == incident_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Incident not found")
    row.status = "cleared"
    row.cleared_at = datetime.now(timezone.utc)
    await db.commit()
    return _orm_dict(row)


@router.get("/vehicles")
async def list_vehicles(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    return [_orm_dict(r) for r in (await db.execute(select(ResponseVehicle).order_by(ResponseVehicle.id.desc()))).scalars().all()]


@router.post("/vehicles", status_code=201)
async def create_vehicle(
    body: VehicleIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = ResponseVehicle(**body.model_dump())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.get("/incidents/kpis")
async def incident_kpis(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    active = (await db.execute(select(func.count(HighwayIncident.id)).where(HighwayIncident.status == "active"))).scalar_one()
    cleared = (await db.execute(select(func.count(HighwayIncident.id)).where(HighwayIncident.status == "cleared"))).scalar_one()
    vehicles = (await db.execute(select(func.count(ResponseVehicle.id)))).scalar_one()
    return {"active": active, "cleared": cleared, "response_vehicles": vehicles}


# ---- ITS / ATMS / TMS / MLFF ----
@router.get("/its")
async def list_its(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    return [_orm_dict(r) for r in (await db.execute(select(ItsDevice).order_by(ItsDevice.id.desc()))).scalars().all()]


@router.post("/its", status_code=201)
async def create_its(
    body: ItsIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = ItsDevice(**body.model_dump(), last_heartbeat=datetime.now(timezone.utc))
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.patch("/its/{device_id}/heartbeat")
async def its_heartbeat(
    device_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    status_value: str = "online",
    health_pct: float = 100,
):
    row = (await db.execute(select(ItsDevice).where(ItsDevice.id == device_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Device not found")
    row.status = status_value
    row.health_pct = health_pct
    row.last_heartbeat = datetime.now(timezone.utc)
    await db.commit()
    return _orm_dict(row)


# ---- Project inventory (civil assets) ----
@router.get("/assets")
async def list_assets(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    return [_orm_dict(r) for r in (await db.execute(select(CivilAsset).order_by(CivilAsset.id.desc()))).scalars().all()]


@router.post("/assets", status_code=201)
async def create_asset(
    body: AssetIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.CONTRACTOR))],
):
    row = CivilAsset(**body.model_dump())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


# ---- Integrations ----
@router.get("/integrations")
async def list_integrations(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    return [_orm_dict(r) for r in (await db.execute(select(IntegrationLink).order_by(IntegrationLink.id.desc()))).scalars().all()]


@router.post("/integrations", status_code=201)
async def create_integration(
    body: IntegrationIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = IntegrationLink(**body.model_dump())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.post("/integrations/{link_id}/sync")
async def sync_integration(
    link_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = (await db.execute(select(IntegrationLink).where(IntegrationLink.id == link_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Integration not found")
    row.last_sync_at = datetime.now(timezone.utc)
    row.status = "connected"
    await write_audit(db, actor_id=user.id, action="integration_sync", entity_type="integration", entity_id=str(link_id))
    await db.commit()
    return _orm_dict(row)


# ---- Backup / DR / BCP ----
@router.get("/backup/jobs")
async def list_backups(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(require_roles(UserRole.ADMIN))]):
    return [_orm_dict(r) for r in (await db.execute(select(BackupJob).order_by(BackupJob.id.desc()))).scalars().all()]


@router.post("/backup/jobs", status_code=201)
async def create_backup(
    body: BackupIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = BackupJob(**body.model_dump())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.post("/backup/jobs/{job_id}/run")
async def run_backup(
    job_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = (await db.execute(select(BackupJob).where(BackupJob.id == job_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(404, "Backup job not found")
    row.last_run_at = datetime.now(timezone.utc)
    row.last_status = "success"
    await write_audit(db, actor_id=user.id, action="backup_run", entity_type="backup", entity_id=str(job_id))
    await db.commit()
    return _orm_dict(row)


@router.get("/bcp")
async def list_bcp(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))]):
    return [_orm_dict(r) for r in (await db.execute(select(BcpItem).order_by(BcpItem.id.desc()))).scalars().all()]


@router.post("/bcp", status_code=201)
async def create_bcp(
    body: BcpIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    row = BcpItem(**body.model_dump())
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


# ---- Executive summary ----
@router.get("/executive")
async def list_executive(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    return [_orm_dict(r) for r in (await db.execute(select(ExecutiveSnapshot).order_by(ExecutiveSnapshot.id.desc()))).scalars().all()]


@router.post("/executive", status_code=201)
async def create_executive(
    body: ExecutiveIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    data = body.model_dump()
    data["planned_expenditure"] = Decimal(str(data["planned_expenditure"]))
    data["actual_expenditure"] = Decimal(str(data["actual_expenditure"]))
    row = ExecutiveSnapshot(**data)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.patch("/executive/{snap_id}")
async def update_executive(
    snap_id: int,
    body: ExecutiveIn,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    row = (await db.execute(select(ExecutiveSnapshot).where(ExecutiveSnapshot.id == snap_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Stretch snapshot not found")
    data = body.model_dump()
    data["planned_expenditure"] = Decimal(str(data["planned_expenditure"]))
    data["actual_expenditure"] = Decimal(str(data["actual_expenditure"]))
    for k, v in data.items():
        setattr(row, k, v)
    await db.commit()
    await db.refresh(row)
    return _orm_dict(row)


@router.delete("/executive/{snap_id}", status_code=204)
async def delete_executive(
    snap_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT))],
):
    row = (await db.execute(select(ExecutiveSnapshot).where(ExecutiveSnapshot.id == snap_id))).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Stretch snapshot not found")
    await db.delete(row)
    await db.commit()


@router.get("/executive/overview")
async def executive_overview(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(get_current_user)],
    project_ids: str | None = None,
):
    """Project Overview figures from the live vendor / BOQ data for the chosen packages
    (comma-separated project ids; all active packages when omitted)."""
    from app.models.billing import Vendor
    from app.models.rate import RateItem

    ids = [int(x) for x in (project_ids or "").split(",") if x.strip().isdigit()]
    pq = select(Project).where(Project.is_active.is_(True))
    if ids:
        pq = pq.where(Project.id.in_(ids))
    projects = (await db.execute(pq.order_by(Project.id))).scalars().all()
    pids = [p.id for p in projects] or [-1]

    items = (await db.execute(select(RateItem).where(RateItem.project_id.in_(pids)))).scalars().all()
    vendors = (await db.execute(select(Vendor).where(Vendor.project_id.in_(pids)))).scalars().all()
    total = sum(float(i.boq_amount or 0) for i in items)
    done = sum(float(i.executed_amount or 0) for i in items)

    by_vendor: dict[int | None, dict[str, float]] = {}
    for i in items:
        row = by_vendor.setdefault(i.vendor_id, {"boq": 0.0, "done": 0.0, "items": 0})
        row["boq"] += float(i.boq_amount or 0)
        row["done"] += float(i.executed_amount or 0)
        row["items"] += 1
    names = {p.id: (p.short_name or p.name) for p in projects}
    vendor_rows = []
    for v in vendors:
        agg = by_vendor.get(v.id, {"boq": 0.0, "done": 0.0, "items": 0})
        vendor_rows.append({
            "id": v.id, "project_id": v.project_id, "name": v.name, "package": names.get(v.project_id, ""), "type_of_work": v.type_of_work,
            "work_order_date": v.work_order_date, "boq_items": int(agg["items"]), "contract_value": round(agg["boq"], 2),
            "work_done": round(agg["done"], 2), "balance": round(agg["boq"] - agg["done"], 2),
            "progress": round(agg["done"] / agg["boq"] * 100, 1) if agg["boq"] else None, "status": v.progress_notes,
        })
    vendor_rows.sort(key=lambda r: r["contract_value"], reverse=True)

    active_inc = (await db.execute(select(func.count(HighwayIncident.id)).where(HighwayIncident.status == "active"))).scalar_one()
    its_offline = (await db.execute(select(func.count(ItsDevice.id)).where(ItsDevice.status != "online"))).scalar_one()
    return {
        "packages": len(projects),
        "vendors": len(vendors),
        "boq_items": len(items),
        "contract_value": round(total, 2),
        "work_done": round(done, 2),
        "balance": round(total - done, 2),
        "physical_progress": round(done / total * 100, 2) if total else 0,
        "vendor_rows": vendor_rows,
        "active_incidents": active_inc,
        "its_not_online": its_offline,
        "toll": {
            "plazas": (await db.execute(select(func.count(TollPlaza.id)))).scalar_one(),
            "total_traffic": int((await db.execute(select(func.coalesce(func.sum(TollDailyStat.total_traffic), 0)))).scalar_one() or 0),
            "total_revenue": float((await db.execute(select(func.coalesce(func.sum(TollDailyStat.revenue), 0)))).scalar_one() or 0),
        },
    }

DRAWING_KEYS = [
    "pnp",
    "tcs",
    "drainage",
    "mnb",
    "mjb",
    "rob",
    "rub",
    "fob",
    "cnc",
    "hpc",
    "bxc",
    "slc",
    "toe_wall",
    "retaining_wall",
    "junction",
    "rcc_drain",
    "safety_plan",
    "others",
]


def _drawing_out(row: ExecutiveDrawing) -> dict[str, Any]:
    try:
        counts = json.loads(row.counts_json or "{}")
    except json.JSONDecodeError:
        counts = {}
    total = sum(int(counts.get(k, 0) or 0) for k in DRAWING_KEYS)
    return {
        "id": row.id,
        "project_code": row.project_code,
        "project_name": row.project_name,
        "region": row.region,
        "ae_name": row.ae_name,
        "counts": {k: int(counts.get(k, 0) or 0) for k in DRAWING_KEYS},
        "total": total,
        "updated_at": row.updated_at,
    }


@router.get("/executive/drawings")
async def list_drawings(db: Annotated[AsyncSession, Depends(get_db)], _: Annotated[User, Depends(get_current_user)]):
    try:
        rows = (await db.execute(select(ExecutiveDrawing).order_by(ExecutiveDrawing.id))).scalars().all()
        items = [_drawing_out(r) for r in rows]
        totals = {k: sum(int(i["counts"][k]) for i in items) for k in DRAWING_KEYS}
        return {
            "keys": DRAWING_KEYS,
            "items": items,
            "totals": totals,
            "grand_total": sum(totals.values()),
            "regions": sorted({i["region"] for i in items if i["region"]}),
            "aes": sorted({i["ae_name"] for i in items if i["ae_name"]}),
        }
    except Exception:
        await db.rollback()
        return {
            "keys": DRAWING_KEYS,
            "items": [],
            "totals": {k: 0 for k in DRAWING_KEYS},
            "grand_total": 0,
            "regions": [],
            "aes": [],
        }


# ---- Seed demo data ----
@router.post("/seed-demo")
async def seed_demo(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    project = (await db.execute(select(Project).order_by(Project.id).limit(1))).scalar_one_or_none()
    pid = project.id if project else None

    if not (await db.execute(select(func.count(TollPlaza.id)))).scalar_one():
        p1 = TollPlaza(name="Plaza A - North", project_id=pid, chainage="45+000", lanes=6, has_etc=True, has_wim=True, tariff_notes="Car ₹65 / LCV ₹105")
        p2 = TollPlaza(name="Plaza B - South", project_id=pid, chainage="112+200", lanes=4, has_etc=True, tariff_notes="Car ₹55")
        db.add_all([p1, p2])
        await db.flush()
        db.add_all(
            [
                TollDailyStat(plaza_id=p1.id, stat_date=date.today(), total_traffic=18240, fastag_pct=91.2, cash_pct=8.8, revenue=Decimal("1450000"), avg_lane_availability=97.5, peak_hour_traffic=2100, avg_waiting_min=1.8),
                TollDailyStat(plaza_id=p2.id, stat_date=date.today(), total_traffic=12400, fastag_pct=88.0, cash_pct=12.0, revenue=Decimal("980000"), avg_lane_availability=95.0, peak_hour_traffic=1500, avg_waiting_min=2.4),
            ]
        )

    if not (await db.execute(select(func.count(Personnel.id)))).scalar_one():
        pe = Personnel(employee_code="EMP-001", full_name="Ravi Kumar", designation="Site Engineer", discipline="Civil", employer="Contractor", deployment_location="Package-1", project_id=pid, joining_date=date(2024, 4, 1))
        db.add(pe)
        await db.flush()
        db.add(AttendanceRecord(personnel_id=pe.id, work_date=date.today(), status="present", in_time="09:05", out_time="18:10", working_hours=8.5, latitude=23.02, longitude=72.57, biometric_verified=True, shift_name="General"))
        db.add(DutyRoster(personnel_id=pe.id, work_date=date.today(), shift_name="General", location="Package-1"))

    if not (await db.execute(select(func.count(HighwayIncident.id)))).scalar_one():
        db.add(
            HighwayIncident(
                incident_code=f"INC-{date.today().strftime('%Y%m%d')}-0001",
                category="breakdown",
                severity="medium",
                status="active",
                description="Heavy vehicle breakdown on LHS",
                chainage="67+350",
                latitude=23.05,
                longitude=72.60,
                source_1033=True,
                project_id=pid,
                created_by_id=user.id,
                detected_at=datetime.now(timezone.utc),
            )
        )
        db.add(ResponseVehicle(vehicle_code="RV-01", vehicle_type="patrol", status="available", base_location="Km 60", project_id=pid))

    if not (await db.execute(select(func.count(ItsDevice.id)))).scalar_one():
        db.add_all(
            [
                ItsDevice(system_type="atms", name="ATMS Node km 50", location="Km 50", status="online", health_pct=98, project_id=pid, last_heartbeat=datetime.now(timezone.utc)),
                ItsDevice(system_type="tms", name="TMS Plaza A", location="Plaza A", status="online", health_pct=96, project_id=pid, last_heartbeat=datetime.now(timezone.utc)),
                ItsDevice(system_type="mlff", name="MLFF Gantries Set-1", location="Km 80", status="degraded", health_pct=72, project_id=pid, last_heartbeat=datetime.now(timezone.utc)),
            ]
        )

    if not (await db.execute(select(func.count(CivilAsset.id)))).scalar_one():
        db.add_all(
            [
                CivilAsset(asset_code="BR-001", asset_type="bridge", name="Major Bridge km 55", chainage_from="55+000", chainage_to="55+120", condition="good", latitude=23.04, longitude=72.58, project_id=pid, last_inspection=date.today()),
                CivilAsset(asset_code="PV-010", asset_type="pavement", name="Flexible pavement stretch", chainage_from="40+000", chainage_to="50+000", condition="fair", project_id=pid),
            ]
        )

    if not (await db.execute(select(func.count(IntegrationLink.id)))).scalar_one():
        for name, code in [
            ("NHAI Central Command Centre", "nhai_ccc"),
            ("ERP", "erp"),
            ("e-Office", "eoffice"),
            ("Data Lake", "datalake"),
            ("Rajmarg Yatra", "rajmarg"),
            ("Emergency 1033", "1033"),
            ("IHMCL Regional ATMS/TMS", "ihmcl"),
        ]:
            db.add(IntegrationLink(name=name, system_code=code, status="configured", notes="Interface ready for credentials"))

    if not (await db.execute(select(func.count(BackupJob.id)))).scalar_one():
        db.add_all(
            [
                BackupJob(job_name="Daily DB incremental", backup_type="incremental", schedule="daily 02:00", location="onsite+offsite", last_status="scheduled"),
                BackupJob(job_name="Weekly full backup", backup_type="full", schedule="Sunday 01:00", location="geo-redundant", last_status="scheduled"),
            ]
        )
        db.add_all(
            [
                BcpItem(title="DR failover drill", category="dr", owner="IT Admin", status="pending"),
                BcpItem(title="Business Continuity Plan review", category="bcp", owner="PMO", status="in_progress"),
            ]
        )

    if not (await db.execute(select(func.count(ExecutiveSnapshot.id)))).scalar_one():
        db.add(
            ExecutiveSnapshot(
                stretch_name=project.name if project else "NHIT Sample Stretch",
                project_id=pid,
                key_features="6-lane, ETC plazas, ATMS coverage",
                total_length_km=120.5,
                physical_progress_pct=68.4,
                planned_expenditure=Decimal("4500000000"),
                actual_expenditure=Decimal("3120000000"),
                toll_plazas_count=2,
                avg_lane_availability=96.2,
                notes="Executive snapshot seeded for demo",
            )
        )

    if not (await db.execute(select(func.count(ExecutiveDrawing.id)))).scalar_one():
        demo = [
            ("14B", "Jabalpur - Lakhnadon", "West", "AE-1", [2, 1, 3, 4, 0, 0, 0, 0, 0, 6, 2, 0, 1, 2, 2, 1, 3, 4]),
            ("13B", "Lakhnadon - Khawasa", "West", "AE-1", [3, 2, 2, 3, 1, 0, 0, 0, 0, 5, 1, 1, 2, 1, 1, 1, 2, 3]),
            ("7A", "Bokhedi - Kelapur", "East", "AE-2", [1, 2, 4, 5, 0, 0, 0, 0, 0, 4, 2, 0, 2, 3, 3, 1, 4, 4]),
            ("14A", "Package 14A", "East", "AE-2", [4, 3, 2, 3, 1, 0, 0, 0, 0, 3, 2, 0, 1, 2, 2, 1, 2, 3]),
            ("AMK", "AMK Stretch", "West", "AE-1", [4, 5, 5, 6, 1, 0, 0, 0, 0, 6, 3, 1, 3, 3, 3, 2, 3, 5]),
        ]
        for code, name, region, ae, vals in demo:
            db.add(
                ExecutiveDrawing(
                    project_code=code,
                    project_name=name,
                    region=region,
                    ae_name=ae,
                    counts_json=json.dumps(dict(zip(DRAWING_KEYS, vals, strict=True))),
                )
            )

    await write_audit(db, actor_id=user.id, action="seed_demo", entity_type="nhit", entity_id="all")
    await db.commit()
    return {"ok": True, "message": "Demo NHIT portal data ready"}
