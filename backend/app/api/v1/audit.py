"""
Audit logs endpoints for FaceGate AI.

Provides complete history of system changes, administrative actions,
access control events, dynamic filtering, pagination, and Excel-ready CSV export.
"""
import csv
from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
import math
from typing import Any, Dict, Optional
from fastapi import APIRouter, Body, Depends, Query, Response
from pydantic import BaseModel
from sqlalchemy import or_
from sqlalchemy.orm import Query as SqlQuery, Session

from app.core.config import settings
from app.core.security import get_current_active_admin
from app.database.session import get_db
from app.models.audit import AuditLog
from app.models.user import User
from app.schemas.common import AuditLogListResponse, AuditLogOut

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_PAGE = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
MAX_EXPORT_LIMIT = 1000
DEFAULT_IP_ADDRESS = "127.0.0.1"
SYSTEM_USER_LABEL = "Hệ thống"

router = APIRouter()


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------
def _format_audit_log_response(item: AuditLog) -> AuditLogOut:
    """Format an AuditLog SQLAlchemy model into an AuditLogOut response schema.

    Args:
        item (AuditLog): Database audit log entity.

    Returns:
        AuditLogOut: Serialized audit log schema.
    """
    return AuditLogOut(
        id=item.id,
        action=item.action,
        user_id=item.user_id,
        user_name=item.user_name or SYSTEM_USER_LABEL,
        entity_type=item.entity_type,
        entity_id=item.entity_id,
        details=item.details,
        ip_address=item.ip_address or DEFAULT_IP_ADDRESS,
        created_at=item.created_at,
    )


# Alias for backward compatibility
_to_audit_out = _format_audit_log_response


def _apply_audit_filters(
    query: SqlQuery,
    keyword: Optional[str] = None,
    action: Optional[str] = None,
    entity_type: Optional[str] = None,
    user_name: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> SqlQuery:
    """Apply dynamic filtering constraints to an AuditLog query.

    Args:
        query (SqlQuery): Base SQLAlchemy query.
        keyword (Optional[str]): Free-text search matching action, user, or entity.
        action (Optional[str]): Action code filter.
        entity_type (Optional[str]): Target entity type filter.
        user_name (Optional[str]): Name of the user performing the action.
        date_from (Optional[str]): Start timestamp (ISO format).
        date_to (Optional[str]): End timestamp (ISO format).

    Returns:
        SqlQuery: Filtered SQLAlchemy query object.
    """
    # 1. Text keyword search across relevant fields
    if keyword and keyword.strip():
        search_pattern = f"%{keyword.strip()}%"
        query = query.filter(
            or_(
                AuditLog.action.ilike(search_pattern),
                AuditLog.user_name.ilike(search_pattern),
                AuditLog.entity_type.ilike(search_pattern),
                AuditLog.entity_id.ilike(search_pattern),
            )
        )

    # 2. Action filter
    if action and action != "ALL":
        query = query.filter(AuditLog.action == action)

    # 3. Entity type filter
    if entity_type and entity_type != "ALL":
        query = query.filter(AuditLog.entity_type == entity_type)

    # 4. User name filter
    if user_name and user_name.strip():
        query = query.filter(AuditLog.user_name.ilike(f"%{user_name.strip()}%"))

    # 5. Temporal range filters
    if date_from:
        try:
            parsed_from = datetime.fromisoformat(date_from)
            query = query.filter(AuditLog.created_at >= parsed_from)
        except (ValueError, TypeError):
            pass

    if date_to:
        try:
            parsed_to = datetime.fromisoformat(date_to)
            query = query.filter(AuditLog.created_at <= parsed_to)
        except (ValueError, TypeError):
            pass

    return query


# ---------------------------------------------------------------------------
# Router Endpoints
# ---------------------------------------------------------------------------
@router.get("", response_model=AuditLogListResponse)
def list_audit_logs(
    q: Optional[str] = Query(None, description="Search keyword in action, user, or entity"),
    action: Optional[str] = Query(None, description="Filter by action code"),
    entity_type: Optional[str] = Query(None, description="Filter by entity type"),
    user_name: Optional[str] = Query(None, description="Filter by user name"),
    date_from: Optional[str] = Query(None, description="Filter from ISO date"),
    date_to: Optional[str] = Query(None, description="Filter to ISO date"),
    page: int = Query(DEFAULT_PAGE, ge=1),
    limit: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve paginated and filtered audit events. Requires administrator privileges.

    Args:
        q (Optional[str]): Free-text search keyword.
        action (Optional[str]): Action code filter.
        entity_type (Optional[str]): Target entity type filter.
        user_name (Optional[str]): User filter.
        date_from (Optional[str]): From timestamp in ISO format.
        date_to (Optional[str]): To timestamp in ISO format.
        page (int): Current page number.
        limit (int): Maximum records per page.
        current_user (User): Administrator user session.
        db (Session): Database session.

    Returns:
        AuditLogListResponse: Paginated list of audit events with pagination metadata.
    """
    # Step 1: Initialize and filter query
    base_query = db.query(AuditLog)
    filtered_query = _apply_audit_filters(
        base_query,
        keyword=q,
        action=action,
        entity_type=entity_type,
        user_name=user_name,
        date_from=date_from,
        date_to=date_to,
    )

    # Step 2: Fetch total count
    total_count = filtered_query.count()

    # Step 3: Fetch paginated items
    items = (
        filtered_query.order_by(AuditLog.created_at.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )

    total_pages = math.ceil(total_count / limit) if total_count > 0 else 1

    return AuditLogListResponse(
        items=[_format_audit_log_response(item) for item in items],
        total=total_count,
        page=page,
        limit=limit,
        total_pages=total_pages,
    )


@router.get("/export")
def export_audit_logs(
    action: Optional[str] = Query(None),
    entity_type: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Response:
    """Export filtered audit activity records into a CSV spreadsheet with UTF-8 BOM.

    Args:
        action (Optional[str]): Action code filter.
        entity_type (Optional[str]): Entity type filter.
        q (Optional[str]): Free-text search keyword.
        current_user (User): Administrator user session.
        db (Session): Database session.

    Returns:
        Response: Encoded CSV stream attachment.
    """
    # Step 1: Build filtered query
    base_query = db.query(AuditLog)
    filtered_query = _apply_audit_filters(
        base_query,
        keyword=q,
        action=action,
        entity_type=entity_type,
    )

    logs = filtered_query.order_by(AuditLog.created_at.desc()).limit(MAX_EXPORT_LIMIT).all()

    # Step 2: Write CSV rows
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "ID",
        "Thoi_gian",
        "Nguoi_thuc_hien",
        "Hanh_dong",
        "Doi_tuong",
        "ID_Doi_tuong",
        "Dia_chi_IP",
        "Chi_tiet",
    ])

    for log in logs:
        timestamp_str = log.created_at.strftime("%Y-%m-%d %H:%M:%S") if log.created_at else ""
        writer.writerow([
            log.id,
            timestamp_str,
            log.user_name or "He thong",
            log.action,
            log.entity_type or "",
            log.entity_id or "",
            log.ip_address or DEFAULT_IP_ADDRESS,
            str(log.details) if log.details else "",
        ])

    csv_payload = "\ufeff" + output.getvalue()
    digest = hashlib.sha256(csv_payload.encode("utf-8")).hexdigest()
    signature = hmac.new(settings.SECRET_KEY.encode("utf-8"), csv_payload.encode("utf-8"), hashlib.sha256).hexdigest()
    export_filename = f"nhat_ky_he_thong_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

    return Response(
        content=csv_payload,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{export_filename}"',
            "X-Audit-Sha256": digest,
            "X-Audit-Signature-Hmac": signature,
        },
    )


class SignedAuditVerifyRequest(BaseModel):
    records: list[Dict[str, Any]]
    exported_at: str
    signature_hmac_sha256: str


def _sign_audit_bundle(records: list[Dict[str, Any]], exported_at: str) -> tuple[str, str]:
    canonical = json.dumps({"exported_at": exported_at, "records": records}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    sha256_hex = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    sig_hex = hmac.new(settings.SECRET_KEY.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return sha256_hex, sig_hex


@router.get("/export-signed", response_model=Dict[str, Any])
def export_signed_audit_package(
    action: Optional[str] = Query(None),
    entity_type: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Export tamper-evident audit logs bundle signed with HMAC-SHA256."""
    base_query = db.query(AuditLog)
    filtered_query = _apply_audit_filters(base_query, keyword=q, action=action, entity_type=entity_type)
    logs = filtered_query.order_by(AuditLog.created_at.desc()).limit(MAX_EXPORT_LIMIT).all()

    records = [
        {
            "id": log.id,
            "action": log.action,
            "user_id": log.user_id,
            "user_name": log.user_name or SYSTEM_USER_LABEL,
            "entity_type": log.entity_type,
            "entity_id": log.entity_id,
            "details": log.details,
            "ip_address": log.ip_address or DEFAULT_IP_ADDRESS,
            "created_at": log.created_at.isoformat() if log.created_at else None,
        }
        for log in logs
    ]
    exported_at = datetime.now(timezone.utc).isoformat()
    sha256_hex, sig_hex = _sign_audit_bundle(records, exported_at)

    return {
        "schema_version": "1.0",
        "exported_at": exported_at,
        "exported_by": current_user.full_name,
        "record_count": len(records),
        "algorithm": "HMAC-SHA256",
        "payload_sha256": sha256_hex,
        "signature_hmac_sha256": sig_hex,
        "records": records,
    }


@router.post("/verify-signature", response_model=Dict[str, Any])
def verify_signed_audit_package(
    payload: SignedAuditVerifyRequest = Body(...),
    current_user: User = Depends(get_current_active_admin),
) -> Any:
    """Verify integrity of a previously exported signed audit bundle."""
    sha256_hex, expected_sig = _sign_audit_bundle(payload.records, payload.exported_at)
    valid = hmac.compare_digest(expected_sig, (payload.signature_hmac_sha256 or "").strip())
    return {
        "valid": valid,
        "record_count": len(payload.records),
        "payload_sha256": sha256_hex,
        "message": "Chữ ký hợp lệ: dữ liệu kiểm toán toàn vẹn." if valid else "Cảnh báo: Chữ ký không khớp hoặc dữ liệu đã bị chỉnh sửa!",
    }
