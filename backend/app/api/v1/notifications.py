"""
Notification endpoints for FaceGate AI.

Handles system announcements, user-specific notifications, read-receipt updates,
bulk mark-as-read operations, and notification lifecycle deletions.
"""
from typing import Any
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.security import get_current_user, normalize_role
from app.database.session import get_db
from app.models.notification import Notification
from app.models.user import User
from app.schemas.common import (
    NotificationCreate,
    NotificationListResponse,
    NotificationOut,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_NOTIFICATION_LIMIT = 20
DEFAULT_NOTIFICATION_OFFSET = 0
MAX_NOTIFICATION_LIMIT = 100

router = APIRouter()


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------
def _format_notification_response(item: Notification) -> NotificationOut:
    """Format a Notification SQLAlchemy entity into a NotificationOut schema.

    Args:
        item (Notification): Database notification model.

    Returns:
        NotificationOut: Serialized notification response model.
    """
    return NotificationOut.model_validate(item)


def _find_notification_by_id(notification_id: str, db: Session) -> Notification:
    """Locate a notification entity by UUID identifier.

    Args:
        notification_id (str): Notification identifier.
        db (Session): Database session.

    Returns:
        Notification: Target database entity.

    Raises:
        HTTPException: 404 status code if notification is not found.
    """
    item = db.query(Notification).filter(Notification.id == notification_id).first()
    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy thông báo",
        )
    return item


# ---------------------------------------------------------------------------
# Router Endpoints
# ---------------------------------------------------------------------------
@router.get("", response_model=NotificationListResponse)
def list_notifications(
    unread_only: bool = Query(False, description="Filter only unread notifications"),
    limit: int = Query(DEFAULT_NOTIFICATION_LIMIT, ge=1, le=MAX_NOTIFICATION_LIMIT),
    offset: int = Query(DEFAULT_NOTIFICATION_OFFSET, ge=0),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve notifications pertinent to the current user (broadcasts and directed).

    Args:
        unread_only (bool): If True, filters only unread entries.
        limit (int): Maximum records to fetch.
        offset (int): Pagination offset.
        current_user (User): Authenticated user session.
        db (Session): Database session.

    Returns:
        NotificationListResponse: Paginated list of notifications with unread counter.
    """
    # Step 1: Query notifications visible to current user (direct or broadcast)
    base_query = db.query(Notification).filter(
        (Notification.user_id == current_user.id) | (Notification.user_id.is_(None))
    )

    if unread_only:
        base_query = base_query.filter(Notification.is_read == False)

    total = base_query.count()

    # Step 2: Calculate unread count
    unread_count = (
        db.query(Notification)
        .filter(
            ((Notification.user_id == current_user.id) | (Notification.user_id.is_(None))),
            Notification.is_read == False,
        )
        .count()
    )

    # Step 3: Fetch paginated records
    items = base_query.order_by(Notification.created_at.desc()).offset(offset).limit(limit).all()

    return NotificationListResponse(
        items=[_format_notification_response(n) for n in items],
        total=total,
        unread_count=unread_count,
    )


@router.post("", response_model=NotificationOut, status_code=status.HTTP_201_CREATED)
def create_notification(
    payload: NotificationCreate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Create a notification (system broadcasts or cross-user notifications require ADMIN)."""
    is_admin = bool(getattr(current_user, "is_superuser", False) or normalize_role(current_user.role) == "ADMIN")
    if not is_admin and (payload.user_id is None or payload.user_id != current_user.id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Chỉ Quản trị viên mới có quyền gửi thông báo cho người khác hoặc toàn hệ thống",
        )

    notification_entry = Notification(
        title=payload.title,
        message=payload.message,
        type=payload.type,
        user_id=payload.user_id,
        is_read=False,
    )

    db.add(notification_entry)
    db.commit()
    db.refresh(notification_entry)

    return _format_notification_response(notification_entry)


@router.post("/{notification_id}/read", response_model=NotificationOut)
def mark_notification_read(
    notification_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Mark an individual notification belonging to current user (or broadcast) as read."""
    item = _find_notification_by_id(notification_id, db)
    is_admin = bool(getattr(current_user, "is_superuser", False) or normalize_role(current_user.role) == "ADMIN")
    if not is_admin and item.user_id is not None and item.user_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Không có quyền truy cập thông báo này")

    item.is_read = True
    db.commit()
    db.refresh(item)

    return _format_notification_response(item)


@router.post("/read-all", response_model=dict)
def mark_all_read(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Mark all unread notifications visible to the current user as read."""
    db.query(Notification).filter(
        (Notification.user_id == current_user.id) | (Notification.user_id.is_(None)),
        Notification.is_read == False,
    ).update({"is_read": True}, synchronize_session=False)

    db.commit()
    return {"success": True, "message": "Đã đánh dấu tất cả thông báo là đã đọc"}


@router.delete("/{notification_id}", response_model=dict)
def delete_notification(
    notification_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """Delete a notification owned by the user (or any notification if ADMIN)."""
    item = _find_notification_by_id(notification_id, db)
    is_admin = bool(getattr(current_user, "is_superuser", False) or normalize_role(current_user.role) == "ADMIN")
    if not is_admin and item.user_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Không có quyền xóa thông báo này")

    db.delete(item)
    db.commit()
    return {"success": True, "message": "Đã xóa thông báo"}
