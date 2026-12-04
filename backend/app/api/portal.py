from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.packages import PACKAGE_IMAGES, PACKAGE_OVERVIEWS
from app.core.database import get_db
from app.core.security import get_current_user, require_roles
from app.models.billing import VENDOR_DOC_TYPES, DocumentFolder, PortalDocument, Vendor, VendorDocument
from app.models.enums import UserRole
from app.models.portal_ops import DocumentVersion, MonthlyProgressReport
from app.models.project import Project
from app.models.user import User
from app.schemas import (
    DocumentFolderOut,
    DocumentOut,
    MprOut,
    VendorCreate,
    VendorDocumentOut,
    VendorOut,
)
from app.services.audit import write_audit
from app.services.issue_service import notify_involved
from app.services.storage import save_upload

docs_router = APIRouter(prefix="/documents", tags=["documents"])
vendors_router = APIRouter(prefix="/vendors", tags=["vendors"])
mpr_router = APIRouter(prefix="/mpr", tags=["mpr"])

STRETCHES = [
    "Jabalpur - Lakhnadon",
    "Lakhnadon - Khawasa",
    "Bokhedi - Kelapur",
]
# Official package details, keyed by the short stretch name above.
PACKAGE_DETAILS = {
    "Jabalpur - Lakhnadon": {
        "title": (
            "Tolling, Operation, Maintenance & Transfer of four lane section from Jabalpur to "
            "Lakhnadon section of NH-30 (Km 880.600 to Km 891.780) and NH-34 (Km 1358.000 to "
            "Km 1428.557) in the State of Madhya Pradesh."
        ),
        "short_name": "Jabalpur – Lakhnadon",
        "location": "NH-30 & NH-34, Madhya Pradesh",
        "chainage_from": "880+600 (NH-30) / 1358+000 (NH-34)",
        "chainage_to": "891+780 (NH-30) / 1428+557 (NH-34)",
    },
    "Lakhnadon - Khawasa": {
        "title": (
            "Tolling, Operation, Maintenance & Transfer of Lakhnadon-Mohagaon-Khawasa Section of "
            "NH-44 in the State of Madhya Pradesh (Mohagaon-Khawasa Section existing Chainage "
            "624+480 km to 653+770 km, Length of the Section = 29.29 km)."
        ),
        "short_name": "Mahagaon – Khawasa",
        "location": "NH-44, Madhya Pradesh",
        "chainage_from": "624+480",
        "chainage_to": "653+770",
    },
    "Bokhedi - Kelapur": {
        "title": (
            "Tolling, Operation, Maintenance & Transfer of Borkhedi–Wadner–Deodhari from "
            "km 36+600 to km 175+000 of NH-44 section in the State of Maharashtra."
        ),
        "short_name": "Borkhedi – Wadner – Kelapur",
        "location": "NH-44, Maharashtra",
        "chainage_from": "36+600",
        "chainage_to": "175+000",
    },
}
# Four disciplines under every package. Civil Related and Toll/ATMS/TMS carry a
# group level (Contract / Project / ITS...) then leaf doc-types; Statutory and
# Financial carry leaf doc-types directly.
DISCIPLINES = [
    "Civil Related",
    "Toll/ATMS/TMS",
    "Statutory & Compliance Documents",
    "Financial Documents",
]

CONTRACT_DOCS = [
    "Concession Agreement (CA)",
    "EPC/HAM/BOT Contract Agreement",
    "O&M Agreement",
    "Letter of Award (LoA)",
    "Letter of Acceptance (LoA)",
    "Work Orders",
    "Change of Scope Orders",
    "Supplementary Agreements",
    "Contract Amendments",
    "Equipment inventory, warranties, AMC, lifecycle records",
    "Digital approvals, comments, review history",
    "Pending approvals, expiring contracts, document status",
]
PROJECT_DOCS = [
    "DPR",
    "Approved Drawings",
    "Good for Construction (GFC) Drawings",
    "As-Built Drawings",
    "BOQ",
    "Technical Specifications",
    "Design Calculations",
    "Project Schedule",
    "Baseline Programme",
    "MIS Reports",
    "Inspection Reports",
    "Audit Reports",
    "Commissioning Certificates",
    "Completion Certificate",
    "O&M Manuals",
]
ITS_DOCS = [
    "System Design Documents (SDD)",
    "FAT Reports",
    "SAT Reports",
    "POC Reports",
    "Network Architecture",
    "IP Addressing Plan",
    "Asset Register",
    "Device Configuration Files",
    "Software Versions",
    "Firmware Repository",
    "OEM Manuals",
    "Warranty Documents",
    "AMC Documents",
]
STATUTORY_DOCS = [
    "NHAI Approvals",
    "IE Certificates",
    "Safety Audit Reports",
    "Environmental Clearances",
    "Insurance Documents",
    "Licenses",
    "Statutory Permissions",
    "Incident Investigation Reports",
]
FINANCIAL_DOCS = [
    "Invoices",
    "Running Account Bills",
    "Payment Certificates",
    "Performance Bank Guarantees",
    "Security Deposits",
    "Insurance Policies",
    "Cost Estimates",
    "Budget Approvals",
]

# discipline -> {group: [leaves]}  OR  discipline -> [leaves]
PACKAGE_TREE: dict[str, object] = {
    "Civil Related": {
        "Contract Documents": CONTRACT_DOCS,
        "Project Documents": PROJECT_DOCS,
    },
    "Toll/ATMS/TMS": {
        "ITS/TMS/ATMS Documents": ITS_DOCS,
    },
    "Statutory & Compliance Documents": STATUTORY_DOCS,
    "Financial Documents": FINANCIAL_DOCS,
}


async def _folder_has_documents(db: AsyncSession, folder_id: int) -> bool:
    """True if this folder or any descendant holds a PortalDocument."""
    stack = [folder_id]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        cnt = (
            await db.execute(
                select(func.count(PortalDocument.id)).where(PortalDocument.folder_id == cur)
            )
        ).scalar_one()
        if cnt:
            return True
        kids = (
            await db.execute(select(DocumentFolder.id).where(DocumentFolder.parent_id == cur))
        ).scalars().all()
        stack.extend(kids)
    return False


async def _ensure_child(
    db: AsyncSession,
    *,
    name: str,
    folder_type: str,
    parent_id: int | None,
    project_id: int | None,
    sort_order: int,
) -> DocumentFolder:
    q = select(DocumentFolder).where(DocumentFolder.name == name)
    q = (
        q.where(DocumentFolder.parent_id == parent_id)
        if parent_id is not None
        else q.where(DocumentFolder.parent_id.is_(None))
    )
    row = (await db.execute(q)).scalars().first()
    if row:
        row.folder_type = folder_type
        row.project_id = project_id
        row.sort_order = sort_order
        return row
    row = DocumentFolder(
        name=name,
        folder_type=folder_type,
        parent_id=parent_id,
        project_id=project_id,
        sort_order=sort_order,
    )
    db.add(row)
    await db.flush()
    return row


async def _prune_children(db: AsyncSession, parent_id: int, allowed: set[str]) -> None:
    """Delete empty child folders whose name is not in the canonical set."""
    kids = (
        await db.execute(select(DocumentFolder).where(DocumentFolder.parent_id == parent_id))
    ).scalars().all()
    for k in kids:
        if k.name not in allowed and not await _folder_has_documents(db, k.id):
            await db.delete(k)
    await db.flush()


async def _find_mpr_leaf(db: AsyncSession, project_id: int) -> int | None:
    """Folder id of the 'Monthly Status Reports (MSR)' leaf (formerly MPR) for a package project."""
    pkg = (
        await db.execute(
            select(DocumentFolder).where(
                DocumentFolder.project_id == project_id,
                DocumentFolder.folder_type == "stretch",
            )
        )
    ).scalars().first()
    if not pkg:
        return None
    civil = (
        await db.execute(
            select(DocumentFolder).where(
                DocumentFolder.parent_id == pkg.id,
                DocumentFolder.name == "Civil Related",
            )
        )
    ).scalars().first()
    if not civil:
        return None
    proj_docs = (
        await db.execute(
            select(DocumentFolder).where(
                DocumentFolder.parent_id == civil.id,
                DocumentFolder.name == "Project Documents",
            )
        )
    ).scalars().first()
    parents = [p.id for p in (proj_docs, civil) if p]
    leaf = (
        await db.execute(
            select(DocumentFolder).where(
                DocumentFolder.parent_id.in_(parents),
                DocumentFolder.name.like("MIS Report%")
                | DocumentFolder.name.like("Monthly Status Report%")
                | DocumentFolder.name.like("Monthly Progress Report%"),
            )
        )
    ).scalars().first()
    return leaf.id if leaf else None


async def _ensure_folder_tree(db: AsyncSession) -> None:
    """Idempotently build 3 package roots -> 4 disciplines -> groups/leaves.

    Prunes empty stray folders so the tree shows only the canonical structure.
    """
    # 1) drop stray top-level folders (not one of the 3 packages) that hold no documents
    roots = (
        await db.execute(select(DocumentFolder).where(DocumentFolder.parent_id.is_(None)))
    ).scalars().all()
    for r in roots:
        if r.name not in STRETCHES and not await _folder_has_documents(db, r.id):
            await db.delete(r)
    await db.flush()

    # 2) (re)build the canonical tree for each package
    for s_idx, stretch in enumerate(STRETCHES):
        project = None
        root = (
            await db.execute(
                select(DocumentFolder).where(
                    DocumentFolder.name == stretch, DocumentFolder.parent_id.is_(None)
                )
            )
        ).scalars().first()
        if root and root.project_id:
            project = (
                await db.execute(select(Project).where(Project.id == root.project_id))
            ).scalar_one_or_none()
        if not project:
            project = (
                await db.execute(select(Project).where(Project.name == stretch))
            ).scalar_one_or_none()
        if not project:
            details = PACKAGE_DETAILS.get(stretch, {})
            project = Project(
                name=stretch,
                title=details.get("title"),
                short_name=details.get("short_name"),
                image_url=PACKAGE_IMAGES.get(stretch),
                location=details.get("location", stretch),
                description=PACKAGE_OVERVIEWS.get(stretch, f"Corridor stretch folder project: {stretch}"),
                chainage_from=details.get("chainage_from", "0+000"),
                chainage_to=details.get("chainage_to", "0+000"),
            )
            db.add(project)
            await db.flush()

        pkg = await _ensure_child(
            db, name=stretch, folder_type="stretch", parent_id=None,
            project_id=project.id, sort_order=s_idx,
        )

        for d_idx, discipline in enumerate(DISCIPLINES):
            disc = await _ensure_child(
                db, name=discipline, folder_type="discipline", parent_id=pkg.id,
                project_id=project.id, sort_order=d_idx,
            )
            spec = PACKAGE_TREE.get(discipline, [])
            if isinstance(spec, dict):
                for g_idx, (group, leaves) in enumerate(spec.items()):
                    grp = await _ensure_child(
                        db, name=group, folder_type="discipline", parent_id=disc.id,
                        project_id=project.id, sort_order=g_idx,
                    )
                    for l_idx, leaf in enumerate(leaves):
                        await _ensure_child(
                            db, name=leaf, folder_type="doctype", parent_id=grp.id,
                            project_id=project.id, sort_order=l_idx,
                        )
                    await _prune_children(db, grp.id, set(leaves))
                await _prune_children(db, disc.id, set(spec.keys()))
            else:
                for l_idx, leaf in enumerate(spec):
                    await _ensure_child(
                        db, name=leaf, folder_type="doctype", parent_id=disc.id,
                        project_id=project.id, sort_order=l_idx,
                    )
                await _prune_children(db, disc.id, set(spec))

        await _prune_children(db, pkg.id, set(DISCIPLINES))

    await db.commit()


def _folder_node(folder: DocumentFolder, counts: dict[int, int], children_map: dict[int, list[DocumentFolder]]) -> DocumentFolderOut:
    kids = children_map.get(folder.id, [])
    return DocumentFolderOut(
        id=folder.id,
        name=folder.name,
        folder_type=folder.folder_type,
        parent_id=folder.parent_id,
        project_id=folder.project_id,
        sort_order=folder.sort_order,
        created_at=folder.created_at,
        document_count=counts.get(folder.id, 0),
        children=[_folder_node(c, counts, children_map) for c in kids],
    )


@docs_router.get("/folders", response_model=list[DocumentFolderOut])
async def list_folders(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    if user.role == UserRole.SURVEYOR:
        raise HTTPException(status_code=403, detail="Surveyors use mobile field tools")
    try:
        await _ensure_folder_tree(db)
    except Exception:
        await db.rollback()

    folders = (
        await db.execute(select(DocumentFolder).order_by(DocumentFolder.sort_order, DocumentFolder.id))
    ).scalars().all()
    count_rows = (
        await db.execute(
            select(PortalDocument.folder_id, func.count(PortalDocument.id))
            .where(PortalDocument.folder_id.is_not(None))
            .group_by(PortalDocument.folder_id)
        )
    ).all()
    counts = {fid: int(c) for fid, c in count_rows if fid is not None}

    children_map: dict[int, list[DocumentFolder]] = {}
    roots: list[DocumentFolder] = []
    for f in folders:
        if f.parent_id is None:
            roots.append(f)
        else:
            children_map.setdefault(f.parent_id, []).append(f)

    return [_folder_node(r, counts, children_map) for r in roots]


@docs_router.post("/folders/seed")
async def seed_folders(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    # Force rebuild only if empty; otherwise return current
    try:
        await _ensure_folder_tree(db)
        await write_audit(
            db, actor_id=user.id, action="document_folders_seed", entity_type="document_folder", entity_id="tree"
        )
        await db.commit()
        return {"ok": True, "message": "Document folder tree ready"}
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        raise HTTPException(status_code=500, detail=f"Could not set up folders: {exc}") from exc


@docs_router.post("/folders", response_model=DocumentFolderOut, status_code=201)
async def create_folder(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    name: Annotated[str, Form()],
    parent_id: Annotated[int | None, Form()] = None,
):
    parent = None
    if parent_id is not None:
        parent = (await db.execute(select(DocumentFolder).where(DocumentFolder.id == parent_id))).scalar_one_or_none()
        if not parent:
            raise HTTPException(404, "Parent folder not found")
    folder = DocumentFolder(
        name=name.strip(),
        folder_type="doctype" if parent else "discipline",
        parent_id=parent.id if parent else None,
        project_id=parent.project_id if parent else None,
        sort_order=0,
    )
    db.add(folder)
    await write_audit(db, actor_id=user.id, action="folder_create", entity_type="document_folder", entity_id=name)
    await db.commit()
    await db.refresh(folder)
    return DocumentFolderOut(
        id=folder.id,
        name=folder.name,
        folder_type=folder.folder_type,
        parent_id=folder.parent_id,
        project_id=folder.project_id,
        sort_order=folder.sort_order,
        created_at=folder.created_at,
        children=[],
        document_count=0,
    )


@docs_router.patch("/folders/{folder_id}", response_model=DocumentFolderOut)
async def rename_folder(
    folder_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    name: Annotated[str, Form()],
):
    folder = (await db.execute(select(DocumentFolder).where(DocumentFolder.id == folder_id))).scalar_one_or_none()
    if not folder:
        raise HTTPException(404, "Folder not found")
    folder.name = name.strip()
    await write_audit(db, actor_id=user.id, action="folder_rename", entity_type="document_folder", entity_id=str(folder_id))
    await db.commit()
    await db.refresh(folder)
    return DocumentFolderOut(
        id=folder.id,
        name=folder.name,
        folder_type=folder.folder_type,
        parent_id=folder.parent_id,
        project_id=folder.project_id,
        sort_order=folder.sort_order,
        created_at=folder.created_at,
        children=[],
        document_count=0,
    )


@docs_router.get("", response_model=list[DocumentOut])
async def list_documents(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    project_id: int | None = None,
    folder_id: int | None = None,
):
    stmt = select(PortalDocument).order_by(PortalDocument.id.desc())
    if project_id:
        stmt = stmt.where(PortalDocument.project_id == project_id)
    if folder_id is not None:
        stmt = stmt.where(PortalDocument.folder_id == folder_id)
    if user.role == UserRole.SURVEYOR:
        raise HTTPException(status_code=403, detail="Surveyors use mobile field tools")
    return (await db.execute(stmt)).scalars().all()


@docs_router.post("", response_model=DocumentOut, status_code=201)
async def upload_document(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT, UserRole.CONTRACTOR))],
    title: Annotated[str, Form()],
    category: Annotated[str, Form()] = "project",
    description: Annotated[str | None, Form()] = None,
    project_id: Annotated[int | None, Form()] = None,
    folder_id: Annotated[int | None, Form()] = None,
    file: UploadFile = File(...),
):
    folder = None
    if folder_id:
        folder = (await db.execute(select(DocumentFolder).where(DocumentFolder.id == folder_id))).scalar_one_or_none()
        if not folder:
            raise HTTPException(status_code=404, detail="Folder not found")
        if folder.folder_type not in ("doctype", "discipline"):
            raise HTTPException(status_code=400, detail="Upload only into a document folder")
        if project_id is None:
            project_id = folder.project_id
        category = folder.name

    path = await save_upload(file, f"doc_{category}")
    doc = PortalDocument(
        project_id=project_id,
        folder_id=folder_id,
        category=category.strip().lower() if isinstance(category, str) else "project",
        title=title.strip(),
        description=description,
        file_path=path,
        uploaded_by_id=user.id,
        current_version=1,
        approval_status="draft",
        classification="internal",
        watermark_text="CONFIDENTIAL — RoadService",
    )
    # keep readable category for doctype folders
    if folder:
        doc.category = folder.name
    db.add(doc)
    await db.flush()
    db.add(
        DocumentVersion(
            document_id=doc.id,
            version_no=1,
            file_path=path,
            change_note="Initial upload",
            uploaded_by_id=user.id,
        )
    )
    await write_audit(
        db,
        actor_id=user.id,
        action="document_upload",
        entity_type="document",
        entity_id=str(doc.id),
        detail=title,
    )
    await notify_involved(
        db,
        "New document uploaded",
        f"{title.strip()} — {doc.category} · by {user.full_name}",
        project_id=project_id,
        link=f"/documents?folder={folder_id}&doc={doc.id}" if folder_id else "/documents",
        actor=user,
        include_team=False,
    )
    await db.commit()
    await db.refresh(doc)
    return doc


@vendors_router.get("", response_model=list[VendorOut])
async def list_vendors(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT, UserRole.CONTRACTOR))],
):
    return (await db.execute(select(Vendor).order_by(Vendor.id.desc()))).scalars().all()


@vendors_router.post("", response_model=VendorOut, status_code=201)
async def create_vendor(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    name: Annotated[str, Form()],
    project_id: Annotated[int | None, Form()] = None,
    contractor_user_id: Annotated[int | None, Form()] = None,
    brief: Annotated[str | None, Form()] = None,
    progress_notes: Annotated[str | None, Form()] = None,
    delay_notes: Annotated[str | None, Form()] = None,
    escalation_matrix: Annotated[str | None, Form()] = None,
    type_of_work: Annotated[str | None, Form()] = None,
    work_order_date: Annotated[str | None, Form()] = None,
    commencement_date: Annotated[str | None, Form()] = None,
    time_limit_completion: Annotated[str | None, Form()] = None,
    defects_liability_period: Annotated[str | None, Form()] = None,
    extension_of_time: Annotated[str | None, Form()] = None,
    remarks: Annotated[str | None, Form()] = None,
    work_order_file: UploadFile | None = File(None),
    loa_file: UploadFile | None = File(None),
):
    from datetime import date as date_cls

    def _parse_date(v: str | None) -> date_cls | None:
        if not v or not str(v).strip():
            return None
        return date_cls.fromisoformat(str(v).strip()[:10])

    work_order_path = None
    loa_path = None
    if work_order_file and work_order_file.filename:
        work_order_path = await save_upload(work_order_file, "vendor_wo")
    if loa_file and loa_file.filename:
        loa_path = await save_upload(loa_file, "vendor_loa")

    vendor = Vendor(
        name=name.strip(),
        project_id=project_id,
        contractor_user_id=contractor_user_id,
        brief=brief,
        progress_notes=progress_notes,
        delay_notes=delay_notes,
        escalation_matrix=escalation_matrix,
        type_of_work=type_of_work,
        work_order_date=_parse_date(work_order_date),
        commencement_date=_parse_date(commencement_date),
        time_limit_completion=time_limit_completion,
        defects_liability_period=defects_liability_period,
        extension_of_time=extension_of_time,
        remarks=remarks,
        work_order_path=work_order_path,
        loa_path=loa_path,
    )
    db.add(vendor)
    await db.flush()
    for doc_type, path, upload in (("work_order", work_order_path, work_order_file), ("loa", loa_path, loa_file)):
        if path:
            db.add(
                VendorDocument(
                    vendor_id=vendor.id,
                    doc_type=doc_type,
                    file_path=path,
                    file_name=upload.filename if upload else None,
                    uploaded_by_id=user.id,
                )
            )
    await db.commit()
    await db.refresh(vendor)
    return vendor


async def _vendor_or_404(db: AsyncSession, vendor_id: int) -> Vendor:
    vendor = (await db.execute(select(Vendor).where(Vendor.id == vendor_id))).scalar_one_or_none()
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")
    return vendor


@vendors_router.get("/{vendor_id}/documents", response_model=list[VendorDocumentOut])
async def list_vendor_documents(
    vendor_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT, UserRole.CONTRACTOR))],
):
    await _vendor_or_404(db, vendor_id)
    rows = await db.execute(
        select(VendorDocument).where(VendorDocument.vendor_id == vendor_id).order_by(VendorDocument.id)
    )
    return rows.scalars().all()


@vendors_router.post("/{vendor_id}/documents", response_model=list[VendorDocumentOut], status_code=201)
async def upload_vendor_documents(
    vendor_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    doc_type: Annotated[str, Form()],
    files: Annotated[list[UploadFile], File()],
):
    """Attach one or more files of a type (work_order, loa, boq, eot, bill)."""
    if doc_type not in VENDOR_DOC_TYPES:
        raise HTTPException(status_code=400, detail=f"doc_type must be one of {', '.join(VENDOR_DOC_TYPES)}")
    vendor = await _vendor_or_404(db, vendor_id)
    created: list[VendorDocument] = []
    for f in files:
        if not f.filename:
            continue
        path = await save_upload(f, f"vendor_{doc_type}_{vendor_id}")
        doc = VendorDocument(
            vendor_id=vendor_id, doc_type=doc_type, file_path=path, file_name=f.filename, uploaded_by_id=user.id
        )
        db.add(doc)
        created.append(doc)
        # Keep the original single-file columns filled for older screens.
        if doc_type == "work_order" and not vendor.work_order_path:
            vendor.work_order_path = path
        if doc_type == "loa" and not vendor.loa_path:
            vendor.loa_path = path
    if not created:
        raise HTTPException(status_code=400, detail="Choose at least one file")
    await db.commit()
    for doc in created:
        await db.refresh(doc)
    return created


@vendors_router.delete("/{vendor_id}/documents/{doc_id}")
async def delete_vendor_document(
    vendor_id: int,
    doc_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    doc = (
        await db.execute(
            select(VendorDocument).where(VendorDocument.id == doc_id, VendorDocument.vendor_id == vendor_id)
        )
    ).scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    vendor = await _vendor_or_404(db, vendor_id)
    if vendor.work_order_path == doc.file_path:
        vendor.work_order_path = None
    if vendor.loa_path == doc.file_path:
        vendor.loa_path = None
    await db.delete(doc)
    await db.commit()
    return {"ok": True}


@mpr_router.get("", response_model=list[MprOut])
async def list_mpr(
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.GOVERNMENT, UserRole.CONTRACTOR))],
    project_id: int | None = None,
    vendor_id: int | None = None,
):
    try:
        try:
            await _ensure_folder_tree(db)
        except Exception:
            await db.rollback()
        stmt = select(MonthlyProgressReport).order_by(MonthlyProgressReport.id.desc())
        if project_id is not None:
            stmt = stmt.where(MonthlyProgressReport.project_id == project_id)
        if vendor_id is not None:
            stmt = stmt.where(MonthlyProgressReport.vendor_id == vendor_id)
        return list((await db.execute(stmt)).scalars().all())
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        # Missing monthly_progress_reports table → empty list (not Failed to fetch)
        detail = str(exc).lower()
        if "monthly_progress" in detail or "does not exist" in detail or "undefinedtable" in detail:
            return []
        raise HTTPException(
            status_code=500,
            detail=f"MPR list failed (run Neon SQL for monthly_progress_reports): {exc}",
        ) from exc


@mpr_router.post("", response_model=MprOut, status_code=201)
async def create_mpr(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.CONTRACTOR, UserRole.ADMIN))],
    package_name: Annotated[str, Form()],
    project_id: Annotated[int, Form()],
    report_month: Annotated[str, Form()],
    vendor_id: Annotated[int | None, Form()] = None,
    toll_plaza: Annotated[str | None, Form()] = None,
    physical_progress: Annotated[str | None, Form()] = None,
    financial_progress: Annotated[str | None, Form()] = None,
    rating_performance: Annotated[str | None, Form()] = None,
    timely_execution: Annotated[str | None, Form()] = None,
    pending_activity: Annotated[str | None, Form()] = None,
    critical_observation: Annotated[str | None, Form()] = None,
    last_remarks: Annotated[str | None, Form()] = None,
    pdf_file: UploadFile | None = File(None),
):
    from datetime import date as date_cls

    await _ensure_folder_tree(db)
    project = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if not project:
        raise HTTPException(404, "Project / package not found")
    if vendor_id:
        vendor = (await db.execute(select(Vendor).where(Vendor.id == vendor_id))).scalar_one_or_none()
        if not vendor:
            raise HTTPException(404, "Vendor not found")

    # Link to the "Monthly Status Reports (MSR)" leaf under Civil Related > Project Documents
    folder_id = await _find_mpr_leaf(db, project_id)

    pdf_path = None
    if pdf_file and pdf_file.filename:
        pdf_path = await save_upload(pdf_file, "mpr_pdf")

    month = date_cls.fromisoformat(report_month.strip()[:10])
    row = MonthlyProgressReport(
        project_id=project_id,
        vendor_id=vendor_id,
        toll_plaza=(toll_plaza or "").strip() or None,
        folder_id=folder_id,
        package_name=package_name.strip() or project.name,
        report_month=month,
        physical_progress=physical_progress,
        financial_progress=financial_progress,
        rating_performance=rating_performance,
        timely_execution=timely_execution,
        pending_activity=pending_activity,
        critical_observation=critical_observation,
        last_remarks=last_remarks,
        pdf_path=pdf_path,
        submitted_by_id=user.id,
    )
    db.add(row)
    await db.flush()

    if folder_id and pdf_path:
        doc = PortalDocument(
            project_id=project_id,
            folder_id=folder_id,
            category="MIS Report",
            title=f"MIS Report {package_name} {month.strftime('%d.%m.%Y')}",
            description=last_remarks,
            file_path=pdf_path,
            uploaded_by_id=user.id,
            current_version=1,
            approval_status="draft",
            classification="internal",
            watermark_text="CONFIDENTIAL — RoadService",
        )
        db.add(doc)
        await db.flush()
        db.add(
            DocumentVersion(
                document_id=doc.id,
                version_no=1,
                file_path=pdf_path,
                change_note="MIS report upload",
                uploaded_by_id=user.id,
            )
        )

    await write_audit(
        db,
        actor_id=user.id,
        action="mpr_create",
        entity_type="mpr",
        entity_id=str(row.id),
        detail=package_name,
    )
    await notify_involved(
        db,
        "New MIS report submitted",
        f"MIS report {package_name} ({month.strftime('%d %b %Y')}) by {user.full_name} — review it.",
        project_id=project_id,
        link=f"/mpr?project={project_id}",
        actor=user,
        include_team=False,
    )
    await db.commit()
    await db.refresh(row)
    return row


@mpr_router.post("/{mpr_id}/pdf", response_model=MprOut)
async def upload_mpr_pdf(
    mpr_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.CONTRACTOR, UserRole.ADMIN))],
    pdf_file: UploadFile = File(...),
):
    row = (
        await db.execute(select(MonthlyProgressReport).where(MonthlyProgressReport.id == mpr_id))
    ).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="MPR not found")
    if not pdf_file.filename:
        raise HTTPException(status_code=400, detail="PDF file required")
    pdf_path = await save_upload(pdf_file, "mpr_pdf")
    row.pdf_path = pdf_path

    if row.folder_id:
        doc = PortalDocument(
            project_id=row.project_id,
            folder_id=row.folder_id,
            category="MIS Report",
            title=f"MPR {row.package_name} {row.report_month}",
            description=row.last_remarks,
            file_path=pdf_path,
            uploaded_by_id=user.id,
            current_version=1,
            approval_status="draft",
            classification="internal",
            watermark_text="CONFIDENTIAL — RoadService",
        )
        db.add(doc)
        await db.flush()
        db.add(
            DocumentVersion(
                document_id=doc.id,
                version_no=1,
                file_path=pdf_path,
                change_note="MPR PDF upload",
                uploaded_by_id=user.id,
            )
        )

    await write_audit(
        db,
        actor_id=user.id,
        action="mpr_pdf_upload",
        entity_type="mpr",
        entity_id=str(row.id),
    )
    await db.commit()
    await db.refresh(row)
    return row


_MPR_REVIEW_STATES = {"pending", "approved", "not_approved"}


@mpr_router.post("/{mpr_id}/review", response_model=MprOut)
async def review_mpr(
    mpr_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    review_status: Annotated[str, Form()],
    review_remark: Annotated[str | None, Form()] = None,
):
    """GMC MIS Expert marks a contractor MPR Approved / Not Approved with a remark."""
    row = (
        await db.execute(select(MonthlyProgressReport).where(MonthlyProgressReport.id == mpr_id))
    ).scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="MPR not found")
    status = (review_status or "").strip().lower().replace(" ", "_").replace("-", "_")
    if status == "not_approved" or status == "notapproved":
        status = "not_approved"
    if status not in _MPR_REVIEW_STATES:
        raise HTTPException(status_code=400, detail="review_status must be approved, not_approved or pending")
    row.review_status = status
    row.review_remark = (review_remark or "").strip() or None
    row.reviewed_by_id = user.id
    row.reviewed_at = datetime.now(timezone.utc)
    await write_audit(
        db,
        actor_id=user.id,
        action="mpr_review",
        entity_type="mpr",
        entity_id=str(row.id),
        detail=f"{status}: {row.review_remark or ''}".strip(),
    )
    verdict = {"approved": "approved", "not_approved": "not approved"}.get(status, "marked pending")
    await notify_involved(
        db,
        f"MIS report {verdict}",
        f"{row.package_name} {row.report_month.strftime('%d %b %Y')} {verdict} by {user.full_name}"
        + (f": {row.review_remark}" if row.review_remark else "."),
        project_id=row.project_id,
        extra_ids=[row.submitted_by_id],
        link=f"/mpr?project={row.project_id}",
        actor=user,
        include_team=False,
    )
    await db.commit()
    await db.refresh(row)
    return row


@vendors_router.patch("/{vendor_id}", response_model=VendorOut)
async def update_vendor(
    vendor_id: int,
    body: VendorCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    vendor = (await db.execute(select(Vendor).where(Vendor.id == vendor_id))).scalar_one_or_none()
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(vendor, k, v)
    await db.commit()
    await db.refresh(vendor)
    return vendor


@vendors_router.delete("/{vendor_id}")
async def delete_vendor(
    vendor_id: int,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
):
    """GMC Experts: delete a vendor together with its BOQ items and their quantity entries."""
    from app.core.schema_guard import delete_vendors

    vendor = (await db.execute(select(Vendor).where(Vendor.id == vendor_id))).scalar_one_or_none()
    if not vendor:
        raise HTTPException(status_code=404, detail="Vendor not found")
    name, project_id = vendor.name, vendor.project_id
    await delete_vendors(db.execute, [vendor_id])
    await notify_involved(
        db,
        "Vendor deleted",
        f"{name} was deleted by {user.full_name}",
        project_id=project_id,
        link="/vendors",
        actor=user,
        include_team=False,
    )
    await db.commit()
    return {"ok": True}


@vendors_router.post("/import-tracker")
async def import_vendor_tracker(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN))],
    project_id: Annotated[int, Form()],
    file: UploadFile = File(...),
    sync: Annotated[bool, Form()] = False,
):
    """Import a WO / PO register + BOQ quantity tracker workbook (sheets "WO_PO_Register" and
    "Quantity_Monitoring"): each order becomes a vendor with its BOQ items. Orders whose WO
    number is already on the package are skipped, so the same file can be uploaded again."""
    import asyncio

    from app.core.schema_guard import insert_tracker
    from app.services.rkjl_tracker import read_tracker

    project = (await db.execute(select(Project).where(Project.id == project_id))).scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    if not (file.filename or "").lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(status_code=400, detail="Upload the tracker Excel file (.xlsx)")
    content = await file.read()
    try:
        orders, items = await asyncio.to_thread(read_tracker, content)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=f"Sheet {exc} not found — use the WO/PO register & BOQ tracker") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"Could not read the workbook: {exc}") from exc
    if not orders:
        raise HTTPException(status_code=400, detail="No work orders found in the WO_PO_Register sheet")
    if sync:
        # Updated workbook: make the package match it (update, add and remove orders / items).
        from app.core.schema_guard import sync_tracker

        result = await sync_tracker(db.execute, project_id, orders, items)
        await notify_involved(
            db,
            "Vendors updated from tracker",
            f"{project.name}: {result['updated_orders']} orders updated, {result['added_orders']} added, "
            f"{result['removed_orders']} removed (by {user.full_name})",
            project_id=project_id,
            link="/vendors",
            actor=user,
            include_team=False,
        )
        await db.commit()
        return {"orders": len(orders), **result}
    added_orders, added_items = await insert_tracker(db.execute, project_id, orders, items)
    await notify_involved(
        db,
        "Vendors imported",
        f"{added_orders} work order(s) with {added_items} BOQ item(s) imported into {project.name} by {user.full_name}",
        project_id=project_id,
        link="/vendors",
        actor=user,
        include_team=False,
    )
    await db.commit()
    return {
        "orders": len(orders),
        "added_orders": added_orders,
        "skipped_orders": len(orders) - added_orders,
        "added_items": added_items,
    }


MIS_COLUMNS = [
    "Date", "Package", "Toll Plaza", "Physical Progress", "Financial Progress", "Rating / Performance",
    "Timely Execution", "Pending Activity", "Critical Observation", "Remarks",
]
_MIS_FIELDS = {
    "date": ("date", "report date", "day"),
    "package": ("package", "project", "project / package"),
    "toll_plaza": ("toll plaza", "plaza", "toll plaza name"),
    "vendor": ("vendor", "agency", "contractor"),
    "physical_progress": ("physical progress", "physical", "physical %"),
    "financial_progress": ("financial progress", "financial", "financial %"),
    "rating_performance": ("rating / performance", "rating", "performance"),
    "timely_execution": ("timely execution",),
    "pending_activity": ("pending activity", "pending activities"),
    "critical_observation": ("critical observation", "critical observations"),
    "last_remarks": ("remarks", "remark", "last remarks"),
}


@mpr_router.get("/template")
async def mis_template(
    _: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.CONTRACTOR, UserRole.GOVERNMENT))],
):
    """Excel layout for uploading MIS reports (one row per package / vendor / day)."""
    from io import BytesIO

    from fastapi.responses import StreamingResponse
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "MIS Report"
    ws.append(MIS_COLUMNS)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="2F4A8F")
    ws.append(["23-11-2026", "Jabalpur - Lakhnadon", "", "45%", "40%", "Good", "On time", "", "", "Sample row - delete"])
    for col, w in zip("ABCDEFGHIJ", (13, 26, 30, 18, 18, 20, 18, 30, 30, 34)):
        ws.column_dimensions[col].width = w
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="mis_report_template.xlsx"'},
    )


@mpr_router.post("/import")
async def import_mis(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(require_roles(UserRole.ADMIN, UserRole.CONTRACTOR))],
    file: UploadFile = File(...),
    project_id: Annotated[int | None, Form()] = None,
):
    """Upload MIS reports from Excel: one row per package / vendor / day. The Package column is
    matched to a package name (or the package chosen on the page is used). A row for the same
    package, vendor and day updates that day's report."""
    from datetime import date as date_cls
    from datetime import datetime as dt_cls
    from io import BytesIO

    import openpyxl

    if not (file.filename or "").lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(400, "Upload an Excel file (.xlsx)")
    try:
        wb = openpyxl.load_workbook(BytesIO(await file.read()), data_only=True, read_only=True)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Could not read the workbook: {exc}") from exc

    projects = (await db.execute(select(Project))).scalars().all()
    vendors = (await db.execute(select(Vendor))).scalars().all()

    def norm(t: str) -> str:
        return "".join(ch for ch in (t or "").lower() if ch.isalnum())

    def find_project(text: str):
        t = norm(text)
        if not t:
            return next((p for p in projects if p.id == project_id), None)
        for p in projects:
            names = [p.name, getattr(p, "short_name", None) or "", getattr(p, "title", None) or ""]
            if any(t and (t in norm(n) or norm(n) in t) for n in names if n):
                return p
        return None

    def to_date(v):
        if isinstance(v, dt_cls):
            return v.date()
        if isinstance(v, date_cls):
            return v
        t = str(v or "").strip()
        for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y", "%d-%b-%Y", "%d %b %Y"):
            try:
                return dt_cls.strptime(t, fmt).date()
            except ValueError:
                continue
        return None

    def cell(v) -> str:
        if v is None:
            return ""
        if isinstance(v, float):
            if 0 < v <= 1 and not v.is_integer():
                return f"{v * 100:.2f}%"
            return str(int(v)) if v.is_integer() else str(v)
        return str(v).strip()

    await _ensure_folder_tree(db)
    added = updated = 0
    errors: list[str] = []
    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        head_i, cols = None, {}
        for i, row in enumerate(rows[:10]):
            labels = [str(c or "").strip().lower() for c in row]
            found = {k: labels.index(a) for k, alts in _MIS_FIELDS.items() for a in alts if a in labels}
            if "date" in found and len(found) >= 3:
                head_i, cols = i, found
                break
        if head_i is None:
            continue
        for n, row in enumerate(rows[head_i + 1:], start=head_i + 2):
            if not any(c not in (None, "") for c in row):
                continue
            get = lambda k: cell(row[cols[k]]) if k in cols and cols[k] < len(row) else ""  # noqa: E731
            day = to_date(row[cols["date"]]) if cols["date"] < len(row) else None
            proj = find_project(get("package"))
            if not day or not proj:
                errors.append(f"{ws.title} row {n}: " + ("date missing / invalid" if not day else "package not found"))
                continue
            plaza = get("toll_plaza").strip() or None
            vname = norm(get("vendor"))
            vendor = next((v for v in vendors if vname and v.project_id == proj.id and norm(v.name) == vname), None) \
                or next((v for v in vendors if vname and norm(v.name) == vname), None)
            data = {k: (get(k) or None) for k in ("physical_progress", "financial_progress", "rating_performance",
                                                  "timely_execution", "pending_activity", "critical_observation",
                                                  "last_remarks")}
            existing = (
                await db.execute(
                    select(MonthlyProgressReport).where(
                        MonthlyProgressReport.project_id == proj.id,
                        MonthlyProgressReport.report_month == day,
                        (MonthlyProgressReport.toll_plaza == plaza) if plaza
                        else (MonthlyProgressReport.vendor_id == vendor.id) if vendor
                        else MonthlyProgressReport.vendor_id.is_(None),
                    )
                )
            ).scalars().first()
            if existing:
                for k, v in data.items():
                    setattr(existing, k, v)
                updated += 1
            else:
                db.add(MonthlyProgressReport(
                    project_id=proj.id, vendor_id=vendor.id if vendor else None, toll_plaza=plaza,
                    folder_id=await _find_mpr_leaf(db, proj.id), package_name=proj.name, report_month=day,
                    submitted_by_id=user.id, **data,
                ))
                added += 1
    wb.close()
    if not added and not updated and not errors:
        raise HTTPException(400, "No MIS rows found - use the template (Date and Package columns are required)")
    await write_audit(db, actor_id=user.id, action="mis_import", entity_type="mpr", entity_id=None,
                      detail=f"{added} added, {updated} updated from {file.filename}")
    await db.commit()
    return {"added": added, "updated": updated, "errors": errors[:50], "error_count": len(errors)}
