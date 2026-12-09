"""
Department management API routes for FaceGate AI.
Provides full CRUD for organizational units, automatic member association counts,
security access level configuration, and cascading department updates.
"""
from __future__ import annotations

from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.security import get_current_active_admin, get_current_user, require_permission
from app.database.session import get_db
from app.models.audit import AuditLog
from app.models.department import Department
from app.models.user import User
from app.schemas.department import (
    DepartmentCreate,
    DepartmentListResponse,
    DepartmentMemberOut,
    DepartmentOut,
    DepartmentUpdate,
)

router = APIRouter()

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS & CONFIGURATION
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_DEPARTMENT_COLOR: str = "#00D4AA"
DEFAULT_ACCESS_LEVEL: str = "STANDARD"
DEFAULT_STATUS: str = "ACTIVE"
SYSTEM_ADMIN_ACTOR_NAME: str = "Admin Quản Trị"


# ─────────────────────────────────────────────────────────────────────────────
# HELPER FUNCTIONS (MODULAR & CLEAN CODE)
# ─────────────────────────────────────────────────────────────────────────────

def _calculate_member_count(dept_name: str, all_user_depts: List[str]) -> int:
    """
    Calculate active member count for a department using fuzzy name matching.

    Args:
        dept_name (str): Name of the department.
        all_user_depts (List[str]): List of all user department strings.

    Returns:
        int: Total matched members count.
    """
    dept_lower = dept_name.lower()
    return sum(
        1 for ud in all_user_depts
        if ud == dept_name or ud.lower() in dept_lower or dept_lower in ud.lower()
    )


def _fetch_department_members(dept_name: str, db: Session) -> List[DepartmentMemberOut]:
    """
    Retrieve and format member profiles assigned to a department.

    Args:
        dept_name (str): Department name to filter by.
        db (Session): Database session.

    Returns:
        List[DepartmentMemberOut]: Formatted member output list.
    """
    all_users = db.query(User).filter(User.is_deleted == False).order_by(User.created_at.desc()).all()
    dept_lower = dept_name.lower()

    matched_users = [
        u for u in all_users
        if u.department and (
            u.department == dept_name
            or u.department.lower() in dept_lower
            or dept_lower in u.department.lower()
        )
    ]

    return [
        DepartmentMemberOut(
            id=u.id,
            employee_id=u.employee_id,
            full_name=u.full_name,
            email=u.email,
            position=u.position or u.role,
            status=u.status,
            avatar_url=u.avatar_url,
        )
        for u in matched_users
    ]


def _format_department_response(dept: Department, member_count: int = 0) -> DepartmentOut:
    """
    Convert a Department ORM entity into DepartmentOut Pydantic schema.

    Args:
        dept (Department): Department ORM instance.
        member_count (int): Computed member count.

    Returns:
        DepartmentOut: Formatted response object.
    """
    if hasattr(DepartmentOut, "model_validate"):
        out = DepartmentOut.model_validate(dept)
    else:
        out = DepartmentOut.from_orm(dept)

    out.member_count = member_count
    return out


# ─────────────────────────────────────────────────────────────────────────────
# DEPARTMENT API ROUTES
# ─────────────────────────────────────────────────────────────────────────────

@router.get("", response_model=DepartmentListResponse)
def list_departments(
    q: Optional[str] = Query(None, description="Search keyword in department name or code"),
    access_level: Optional[str] = Query(None, description="Filter by security access level"),
    status: Optional[str] = Query(None, description="Filter by status (ACTIVE / INACTIVE)"),
    current_user: User = Depends(require_permission("departments:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve all departments with dynamic live employee member counts.

    Args:
        q (Optional[str]): Keyword search query.
        access_level (Optional[str]): Filter by access level.
        status (Optional[str]): Status filter.
        current_user (User): Authenticated operator.
        db (Session): Database session.

    Returns:
        DepartmentListResponse: List of departments with calculated member counts.
    """
    query = db.query(Department)

    if q and q.strip():
        search_pattern = f"%{q.strip()}%"
        query = query.filter(
            (Department.name.ilike(search_pattern)) | (Department.code.ilike(search_pattern))
        )

    if access_level and access_level != "all":
        query = query.filter(Department.access_level == access_level)

    if status and status != "all":
        query = query.filter(Department.status == status)

    department_records = query.order_by(Department.created_at.asc()).all()

    # Pre-fetch user departments for in-memory count calculation
    all_user_depts = [
        u[0].strip()
        for u in db.query(User.department).filter(User.department.isnot(None), User.is_deleted == False).all()
        if u[0]
    ]

    items: List[DepartmentOut] = []
    for dept in department_records:
        count = _calculate_member_count(dept.name, all_user_depts)
        items.append(_format_department_response(dept, member_count=count))

    return DepartmentListResponse(items=items, total=len(items))


@router.get("/{department_id}", response_model=DepartmentOut)
def get_department_detail(
    department_id: str,
    current_user: User = Depends(require_permission("departments:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve comprehensive department details including assigned personnel.

    Args:
        department_id (str): Department identifier.
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        DepartmentOut: Department details with members list.

    Raises:
        HTTPException: If department not found.
    """
    dept = db.query(Department).filter(Department.id == department_id).first()
    if not dept:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Phòng ban không tồn tại trong hệ thống.",
        )

    members = _fetch_department_members(dept.name, db)
    out = _format_department_response(dept, member_count=len(members))
    out.members = members
    return out


@router.post("", response_model=DepartmentOut, status_code=status.HTTP_201_CREATED)
def create_department(
    payload: DepartmentCreate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Create a new organizational department record.

    Args:
        payload (DepartmentCreate): Input department attributes.
        current_user (User): Admin performing creation.
        db (Session): Database session.

    Returns:
        DepartmentOut: Created department record.

    Raises:
        HTTPException: If department code or name already exists.
    """
    clean_code = payload.code.strip().upper()
    clean_name = payload.name.strip()

    if db.query(Department).filter(Department.code == clean_code).first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Mã phòng ban '{clean_code}' đã tồn tại trong CSDL.",
        )

    if db.query(Department).filter(Department.name == clean_name).first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Tên phòng ban '{clean_name}' đã tồn tại trong CSDL.",
        )

    dept = Department(
        code=clean_code,
        name=clean_name,
        description=payload.description.strip() if payload.description else None,
        manager_name=payload.manager_name.strip() if payload.manager_name else None,
        contact_email=payload.contact_email.strip() if payload.contact_email else None,
        contact_phone=payload.contact_phone.strip() if payload.contact_phone else None,
        location=payload.location.strip() if payload.location else None,
        access_level=payload.access_level or DEFAULT_ACCESS_LEVEL,
        allowed_doors=payload.allowed_doors or [],
        color=payload.color or DEFAULT_DEPARTMENT_COLOR,
        status=payload.status or DEFAULT_STATUS,
    )
    db.add(dept)

    audit = AuditLog(
        action="DEPARTMENT_CREATE",
        user_name=current_user.full_name or SYSTEM_ADMIN_ACTOR_NAME,
        entity_type="department",
        entity_id=dept.id,
        details={"code": dept.code, "name": dept.name},
    )
    db.add(audit)
    db.commit()
    db.refresh(dept)

    return _format_department_response(dept, member_count=0)


@router.put("/{department_id}", response_model=DepartmentOut)
def update_department(
    department_id: str,
    payload: DepartmentUpdate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Update department metadata and cascade name updates to all assigned employees.

    Args:
        department_id (str): Department identifier to update.
        payload (DepartmentUpdate): Updated fields.
        current_user (User): Admin executing update.
        db (Session): Database session.

    Returns:
        DepartmentOut: Updated department details.
    """
    dept = db.query(Department).filter(Department.id == department_id).first()
    if not dept:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Phòng ban không tồn tại trong hệ thống.",
        )

    old_name = dept.name
    data = payload.model_dump(exclude_unset=True) if hasattr(payload, "model_dump") else payload.dict(exclude_unset=True)

    # 1. Update and validate department code
    if "code" in data and data["code"]:
        new_code = data["code"].strip().upper()
        existing = db.query(Department).filter(Department.code == new_code, Department.id != department_id).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Mã phòng ban '{new_code}' đã được sử dụng.",
            )
        dept.code = new_code

    # 2. Update and cascade department name
    if "name" in data and data["name"]:
        new_name = data["name"].strip()
        existing = db.query(Department).filter(Department.name == new_name, Department.id != department_id).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Tên phòng ban '{new_name}' đã được sử dụng.",
            )
        dept.name = new_name

        if new_name != old_name:
            db.query(User).filter(User.department == old_name).update(
                {User.department: new_name}, synchronize_session=False
            )

    # 3. Update remaining attributes
    updatable_fields = [
        "description", "manager_name", "contact_email", "contact_phone",
        "location", "access_level", "allowed_doors", "color", "status"
    ]
    for field_name in updatable_fields:
        if field_name in data and data[field_name] is not None:
            setattr(dept, field_name, data[field_name])

    # 4. Audit Log & Commit
    audit = AuditLog(
        action="DEPARTMENT_UPDATE",
        user_name=current_user.full_name or SYSTEM_ADMIN_ACTOR_NAME,
        entity_type="department",
        entity_id=dept.id,
        details={"code": dept.code, "name": dept.name, "updated_fields": list(data.keys())},
    )
    db.add(audit)
    db.commit()
    db.refresh(dept)

    count = db.query(User).filter(User.department == dept.name, User.is_deleted == False).count()
    return _format_department_response(dept, member_count=count)


@router.delete("/{department_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_department(
    department_id: str,
    force: bool = Query(False, description="Xóa cưỡng chế kể cả khi có nhân viên đang trực thuộc"),
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> None:
    """
    Remove a department from database with protection against orphan personnel.

    Args:
        department_id (str): Department ID to remove.
        force (bool): Force delete flag.
        current_user (User): Admin performing deletion.
        db (Session): Database session.

    Raises:
        HTTPException: If department contains employees and force is False.
    """
    dept = db.query(Department).filter(Department.id == department_id).first()
    if not dept:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Phòng ban không tồn tại trong hệ thống.",
        )

    user_count = db.query(User).filter(User.department == dept.name, User.is_deleted == False).count()
    if user_count > 0 and not force:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Phòng ban '{dept.name}' hiện đang có {user_count} nhân viên. Không thể xóa!",
        )

    if user_count > 0 and force:
        db.query(User).filter(User.department == dept.name).update(
            {User.department: None}, synchronize_session=False
        )

    audit = AuditLog(
        action="DEPARTMENT_DELETE",
        user_name=current_user.full_name or SYSTEM_ADMIN_ACTOR_NAME,
        entity_type="department",
        entity_id=dept.id,
        details={"code": dept.code, "name": dept.name, "force": force},
    )
    db.add(audit)
    db.delete(dept)
    db.commit()
