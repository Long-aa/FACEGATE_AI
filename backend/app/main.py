from contextlib import asynccontextmanager
import logging
from pathlib import Path
import time
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session
from app.api.v1.router import api_router
from app.core.config import settings
from app.core.logging import setup_logging
from app.core.security import (
    decode_access_token,
    get_current_user_or_service,
    normalize_role,
    require_permission,
)
from app.database.session import SessionLocal, engine, get_db
from app.integrations.ai_service_client import ai_client
from app.integrations.device_service_client import device_client
from app.models.face import ensure_face_vector_schema
from app.models.user import User
from app.services.alert_engine import (
    ensure_default_policies,
    ensure_phase2_alert_schema,
    ensure_phase4_enterprise_schema,
)
from app.services.alert_watchdog import alert_watchdog
from app.services.hr_attendance_service import ensure_attendance_schema
from app.services.metrics_service import metrics_registry
from app.services.rtsp_worker import rtsp_stream_manager
from app.services.snapshot_service import UPLOADS_DIR, ensure_upload_dirs
from app.websocket.manager import ws_manager

setup_logging()
ensure_upload_dirs()
_startup_logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize and tear down background real-time services."""
    ensure_upload_dirs()
    # In production/staging, schema migrations are managed by Alembic (`alembic upgrade head`)
    # to avoid multi-worker DDL lock races at startup.
    if not settings.is_production:
        ensure_phase2_alert_schema(engine)
        ensure_phase4_enterprise_schema(engine)
        ensure_attendance_schema(engine)
    ensure_face_vector_schema(engine)
    for warn_msg in settings.enforce_runtime_security():
        _startup_logger.warning(f"[SECURITY CONFIG] {warn_msg}")

    db = SessionLocal()
    try:
        ensure_default_policies(db)
    except Exception as exc:
        _startup_logger.warning(f"Startup default policy init skipped: {exc}")
    finally:
        db.close()

    await ws_manager.start()
    await rtsp_stream_manager.start_control_listener()
    await alert_watchdog.start()
    try:
        yield
    finally:
        await rtsp_stream_manager.stop_all()
        await alert_watchdog.stop()
        await ws_manager.stop()
        await ai_client.aclose()
        await device_client.aclose()


app = FastAPI(
    title="FaceGate AI Backend",
    version="1.0.0",
    description="AI-powered access control system backend",
    openapi_url=f"{settings.API_V1_STR}/openapi.json" if settings.DEBUG else None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def prometheus_http_metrics_middleware(request: Request, call_next):
    start = time.monotonic()
    response = await call_next(request)
    if request.url.path != "/metrics":
        route = request.scope.get("route")
        route_path = getattr(route, "path", "unmatched")
        metrics_registry.record_http_request(
            request.method,
            route_path,
            response.status_code,
            time.monotonic() - start,
        )
    return response


@app.get("/uploads/{file_path:path}", include_in_schema=False)
def serve_protected_upload(
    file_path: str,
    current_user: User = Depends(require_permission("alerts:view")),
):
    """Serve alert snapshots only to authenticated SECURITY/ADMIN users with path traversal protection."""
    base_dir = UPLOADS_DIR.resolve()
    target = (base_dir / file_path).resolve()
    try:
        if not target.is_relative_to(base_dir) or not target.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tệp")
    except ValueError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Đường dẫn không hợp lệ")
    return FileResponse(str(target), media_type="image/jpeg" if target.suffix.lower() in (".jpg", ".jpeg") else None)


app.include_router(api_router, prefix=settings.API_V1_STR)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Ensure unhandled exceptions return JSON with CORS headers without leaking tracebacks in production."""
    origin = request.headers.get("origin")
    headers = {}
    if origin and (origin in settings.ALLOWED_ORIGINS or "*" in settings.ALLOWED_ORIGINS):
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
    _startup_logger.exception(f"Unhandled exception on {request.method} {request.url.path}")
    detail = f"Lỗi máy chủ nội bộ: {str(exc)}" if settings.DEBUG else "Lỗi máy chủ nội bộ. Vui lòng thử lại sau."
    return JSONResponse(
        status_code=500,
        content={"detail": detail},
        headers=headers,
    )


def _authenticate_websocket(websocket: WebSocket) -> Optional[User]:
    """Authenticate WebSocket via HttpOnly cookie or Authorization header (never URL query string)."""
    token = websocket.cookies.get("access_token")
    if not token:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1].strip()
    if not token:
        return None
    payload = decode_access_token(token)
    if not payload or "sub" not in payload:
        return None
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.id == payload["sub"], User.is_deleted == False).first()
        if not user or user.status != "ACTIVE":
            return None
        db.expunge(user)
        return user
    except Exception:
        return None
    finally:
        db.close()


@app.websocket("/ws/events")
@app.websocket(f"{settings.API_V1_STR}/recognition/ws")
async def websocket_events_endpoint(websocket: WebSocket):
    """Authenticated & role-scoped realtime WebSocket endpoint."""
    ws_user = _authenticate_websocket(websocket)
    if not ws_user:
        await websocket.close(code=1008)
        return
    await ws_manager.connect(
        websocket,
        role=normalize_role(ws_user.role),
        user_id=ws_user.id,
    )
    try:
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception:
        ws_manager.disconnect(websocket)


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "FaceGate AI Backend"}


@app.get("/metrics", include_in_schema=False)
def prometheus_metrics(
    current_actor: User = Depends(get_current_user_or_service),
    db: Session = Depends(get_db),
):
    """Prometheus text exposition endpoint restricted to internal service, Admin, or Security."""
    role = normalize_role(getattr(current_actor, "role", ""))
    if not getattr(current_actor, "is_superuser", False) and role not in ("ADMIN", "SECURITY"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Không có quyền truy cập metrics")
    body = metrics_registry.render_prometheus_text(db)
    return Response(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")
