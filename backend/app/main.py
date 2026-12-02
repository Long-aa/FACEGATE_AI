from contextlib import asynccontextmanager
import time
from fastapi import Depends, FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from app.api.v1.router import api_router
from app.core.config import settings
from app.core.logging import setup_logging
from app.database.session import SessionLocal, engine, get_db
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize and tear down background real-time services."""
    ensure_upload_dirs()
    ensure_phase2_alert_schema(engine)
    ensure_phase4_enterprise_schema(engine)
    ensure_attendance_schema(engine)
    db = SessionLocal()
    try:
        ensure_default_policies(db)
    except Exception:
        pass
    finally:
        db.close()

    await ws_manager.start()
    await alert_watchdog.start()
    try:
        yield
    finally:
        await rtsp_stream_manager.stop_all()
        await alert_watchdog.stop()
        await ws_manager.stop()


app = FastAPI(
    title="FaceGate AI Backend",
    version="1.0.0",
    description="AI-powered access control system backend",
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    lifespan=lifespan,
)

app.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")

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
        metrics_registry.record_http_request(
            request.method,
            request.url.path,
            response.status_code,
            time.monotonic() - start,
        )
    return response


app.include_router(api_router, prefix=settings.API_V1_STR)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Ensure unhandled exceptions return JSON with CORS headers instead of bare 500."""
    origin = request.headers.get("origin")
    headers = {}
    if origin and (origin in settings.ALLOWED_ORIGINS or "*" in settings.ALLOWED_ORIGINS):
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
    return JSONResponse(
        status_code=500,
        content={"detail": f"Lỗi máy chủ nội bộ: {str(exc)}"},
        headers=headers,
    )


@app.websocket("/ws/events")
@app.websocket(f"{settings.API_V1_STR}/recognition/ws")
async def websocket_events_endpoint(websocket: WebSocket):
    """Realtime WebSocket endpoint streaming recognition events, door states, and alerts."""
    await ws_manager.connect(websocket)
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
def prometheus_metrics(db: Session = Depends(get_db)):
    """Prometheus text exposition endpoint for observability scraping."""
    body = metrics_registry.render_prometheus_text(db)
    return Response(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")

