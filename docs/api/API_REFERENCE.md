# API Reference & WebSocket Protocol

Tài liệu đặc tả giao tiếp REST API và WebSocket cho cả 3 dịch vụ backend của **FaceGate AI**:
- **Backend API Core**: `http://localhost:8000` (Swagger UI tại `/docs` khi bật `DEBUG=True`)
- **AI Service**: `http://localhost:8001`
- **Device Service**: `http://localhost:8002`

---

## 1. Xác thực & Bảo mật kết nối

### 1.1 Client -> Backend API (`:8000`)
- **JWT HttpOnly Cookie (Khuyến nghị cho Web Frontend)**: Sau khi gọi `POST /api/v1/auth/login`, server đặt cookie phiên bảo mật (`HttpOnly`, `SameSite=Lax`, gửi kèm `credentials: "include"`).
- **Bearer Token Header**: Hỗ trợ truyền `Authorization: Bearer <access_token>` cho công cụ tự động hóa, mobile hoặc thiết bị biên (`DEVICE`).
- **RBAC (4 vai trò)**: `ADMIN`, `SECURITY`, `STAFF`, `DEVICE`. Các endpoint quản trị/nhạy cảm trả về `403 Forbidden` nếu thiếu quyền; endpoint không có phiên hợp lệ trả `401 Unauthorized`.
- **Bảo vệ ảnh tải lên (`GET /uploads/{file_path}`)**: Yêu cầu đăng nhập hợp lệ, chống Path Traversal (`..`), trả ảnh khuôn mặt/snapshot một cách an toàn.

### 1.2 Giao tiếp nội bộ giữa các Microservices (`:8000` <-> `:8001` & `:8002`)
Mọi endpoint nghiệp vụ của **AI Service** (`:8001`), **Device Service** (`:8002`) và callback phần cứng `POST /api/v1/doors/{door_id}/hardware-event` đều bắt buộc kèm header:

```http
X-Internal-Service-Key: <INTERNAL_SERVICE_KEY>
```

Server xác thực bằng so sánh thời gian hằng (`hmac.compare_digest`), trả `403 Forbidden` nếu sai hoặc thiếu khóa.

---

## 2. Backend API Core (`:8000`)

### 2.1 System & Health Endpoints
| Method | Endpoint | Mô tả |
| :--- | :--- | :--- |
| `GET` | `/health` | Kiểm tra tình trạng Backend, kết nối DB và trạng thái hệ thống |
| `GET` | `/metrics` | Xuất chỉ số Prometheus (`http_requests_total`, latency, recognition metrics) |
| `GET` | `/uploads/{file_path}` | Tải ảnh đại diện / ảnh khuôn mặt / snapshot (yêu cầu xác thực) |
| `WS` | `/ws/events` | Kênh WebSocket thời gian thực chính (đồng bộ sự kiện nhận diện, cửa, cảnh báo) |

### 2.2 Auth (`/api/v1/auth`)
| Method | Endpoint | Mô tả |
| :--- | :--- | :--- |
| `POST` | `/api/v1/auth/login` | Đăng nhập bằng email/employee_id & mật khẩu, đặt HttpOnly Cookie + trả JWT |
| `POST` | `/api/v1/auth/logout` | Đăng xuất và thu hồi Cookie phiên |
| `GET` | `/api/v1/auth/me` | Lấy hồ sơ người dùng đang đăng nhập & danh sách quyền hiện hành |

**Ví dụ `POST /api/v1/auth/login`:**
```json
// Request
{
  "email": "admin@facegate.ai",
  "password": "********"
}

// Response 200 OK
{
  "access_token": "eyJhbGciOiJIUzI1NiIs...",
  "token_type": "bearer",
  "user": {
    "id": "...",
    "employee_id": "ADMIN-001",
    "full_name": "System Admin",
    "role": "ADMIN",
    "status": "ACTIVE"
  }
}
```

### 2.3 Face Recognition (`/api/v1/recognition`) — Luồng Zero-Trust 10 bước
| Method | Endpoint | Mô tả |
| :--- | :--- | :--- |
| `POST` | `/api/v1/recognition/verify` | Xác thực khuôn mặt 10 bước (Detection -> Quality -> PAD -> Embedding -> Integrity -> Threshold/L2/Margin -> RBAC -> Door Unlock -> Audit) |
| `GET` | `/api/v1/recognition/logs` | Lấy nhật ký nhận diện gần nhất |

**Ví dụ `POST /api/v1/recognition/verify`:**
```json
// Request
{
  "image_base64": "data:image/jpeg;base64,/9j/4AAQ...",
  "frames_base64": [
    "data:image/jpeg;base64,/9j/4AAQ...",
    "data:image/jpeg;base64,/9j/4AAQ..."
  ],
  "door_id": "door-uuid-01",
  "camera_id": "cam-uuid-01",
  "client_liveness_score": 0.92,
  "multi_frame_count": 2,
  "face_count": 1
}

// Response 200 OK (Thành công - Mở cửa)
{
  "status": "AUTHORIZED",
  "result": "GRANTED",
  "access_granted": true,
  "door_unlocked": true,
  "employee_id": "EMP-001",
  "user_name": "Nguyen Van A",
  "department": "Engineering",
  "cosine_score": 0.742,
  "face_distance": 0.718,
  "confidence": 74.2,
  "liveness_passed": true,
  "liveness_score": 0.91,
  "ai_model": "sface_128d",
  "latency_ms": 148,
  "reason": "AUTHORIZED"
}
```

> **6 giá trị `status` chuẩn:** `AUTHORIZED`, `UNKNOWN`, `LOW_CONFIDENCE`, `SPOOF_DETECTED`, `INACTIVE_USER`, `ACCESS_DENIED`.  
> `door_unlocked` **chỉ** bằng `true` khi và chỉ khi `status == "AUTHORIZED"`.

### 2.4 Face Registration & Profiles (`/api/v1/faces`)
| Method | Endpoint | Mô tả |
| :--- | :--- | :--- |
| `GET` | `/api/v1/faces/pre-check` | Kiểm tra sẵn sàng AI Engine & điều kiện đăng ký chung |
| `GET` | `/api/v1/faces/pre-check/{employee_id}` | Kiểm tra trạng thái hồ sơ khuôn mặt của một nhân viên trước khi đăng ký |
| `POST` | `/api/v1/faces/verify-camera` | Kiểm tra chất lượng khung hình camera trực tiếp trước khi thu mẫu |
| `GET` | `/api/v1/faces` | Danh sách toàn bộ hồ sơ khuôn mặt đã đăng ký |
| `GET` | `/api/v1/faces/{employee_id}` | Chi tiết hồ sơ khuôn mặt theo `employee_id` |
| `POST` | `/api/v1/faces/enroll` | Đăng ký/Cập nhật 5 góc mặt (chạy PAD, chất lượng, nhất quán cùng phiên, chống trùng lặp chéo tài khoản `409 Conflict`, ký HMAC-SHA256 v3) |
| `POST` | `/api/v1/faces/upgrade-embeddings` | Nâng cấp hàng loạt hồ sơ legacy từ ảnh gốc lên chuẩn Deep CNN + HMAC v3 |
| `DELETE` | `/api/v1/faces/{employee_id}` | Xóa hồ sơ khuôn mặt của nhân viên và ghi `AuditLog` (`FACE_DELETE`) |

### 2.5 Doors, Virtual Door & Hardware Bridge (`/api/v1/doors`)
| Method | Endpoint | Mô tả |
| :--- | :--- | :--- |
| `GET` / `POST` | `/api/v1/doors` | Danh sách / Tạo mới thiết bị cửa |
| `GET` / `PUT` / `DELETE` | `/api/v1/doors/{door_id}` | Xem / Cập nhật / Xóa mềm cửa |
| `POST` | `/api/v1/doors/{door_id}/unlock` | Mở khóa cửa thủ công (chuyển `VirtualDoor` sang `UNLOCKED` + gọi Device Service) |
| `POST` | `/api/v1/doors/{door_id}/lock` | Khóa cửa thủ công ngay lập tức |
| `GET` | `/api/v1/doors/virtual-states` | Lấy trạng thái thời gian thực toàn bộ máy trạng thái cửa ảo |
| `GET` | `/api/v1/doors/{door_id}/virtual-state` | Lấy trạng thái cửa ảo cụ thể (`LOCKED`, `UNLOCKED`, `HELD_OPEN`, `FORCED_OPEN`, `EMERGENCY_*`) |
| `POST` | `/api/v1/doors/{door_id}/simulate` | Giả lập cảm biến cửa (`OPEN`, `CLOSE`, `HELD`, `FORCE`, `RESET_ALARM`) để kiểm thử |
| `GET` | `/api/v1/doors/hardware-health` | Kiểm tra tình trạng kết nối tới Device Service (`:8002`) |
| `POST` | `/api/v1/doors/{door_id}/hardware-event` | Callback nhận sự kiện cảm biến vật lý từ Device Service (yêu cầu `X-Internal-Service-Key`) |
| `POST` | `/api/v1/doors/emergency/evacuate` | Mở toàn bộ cửa thoát hiểm khẩn cấp (cháy nổ) |
| `POST` | `/api/v1/doors/emergency/lockdown` | Khóa cứng toàn bộ hệ thống cửa khẩn cấp |
| `POST` | `/api/v1/doors/emergency/reset` | Đưa toàn bộ cửa về trạng thái vận hành bình thường |

### 2.6 Alerts & Incident SLA Center (`/api/v1/alerts`)
| Method | Endpoint | Mô tả |
| :--- | :--- | :--- |
| `GET` | `/api/v1/alerts` | Danh sách cảnh báo (lọc theo `priority`, `status`, `severity`, `category`) |
| `GET` | `/api/v1/alerts/unresolved-count` | Đếm số cảnh báo chưa xử lý |
| `GET` | `/api/v1/alerts/sla-metrics` | Thống kê MTTA, MTTR và tỷ lệ đạt SLA theo `P1`–`P4` |
| `GET` / `PUT` | `/api/v1/alerts/policies`, `/policies/{priority}` | Xem / Cập nhật chính sách SLA & leo thang `P1`–`P4` |
| `GET` | `/api/v1/alerts/operators` | Danh sách trực ban an ninh có thể phân công |
| `GET` | `/api/v1/alerts/{alert_id}` | Chi tiết cảnh báo kèm `alert_timelines` |
| `PUT` | `/api/v1/alerts/{alert_id}/acknowledge` | Xác nhận tiếp nhận sự cố (tính `mtta_seconds`) |
| `PUT` | `/api/v1/alerts/acknowledge-all` | Xác nhận hàng loạt cảnh báo chưa xử lý |
| `PUT` | `/api/v1/alerts/{alert_id}/assign` | Phân công người xử lý sự cố |
| `POST` | `/api/v1/alerts/{alert_id}/notes` | Ghi chú tiến độ xử lý vào timeline |
| `PUT` | `/api/v1/alerts/{alert_id}/resolve` | Đóng sự cố với `resolution_code` & `resolution_note` (tính `mttr_seconds`) |
| `DELETE` | `/api/v1/alerts/{alert_id}` | Xóa cảnh báo (`ADMIN`) |

### 2.7 Users, Departments, Roles & Access Rules
| Nhóm Router | Các Endpoint chính |
| :--- | :--- |
| **Users** (`/api/v1/users`) | `GET/POST ""`, `GET /next-employee-id`, `GET/PUT/DELETE /{user_id}`, `PUT /{user_id}/status`, `GET /{user_id}/access-history` |
| **Departments** (`/api/v1/departments`) | `GET/POST ""`, `GET/PUT/DELETE /{department_id}` |
| **Roles** (`/api/v1/roles`) | `GET ""`, `GET /permissions/available`, `GET /{code}`, `PUT /{code}/permissions` |
| **Access Rules** (`/api/v1/access-rules`) | `GET/POST ""`, `GET/PUT/DELETE /{rule_id}` |

### 2.8 Cameras, Sites/Zones & Dashboard
| Nhóm Router | Các Endpoint chính |
| :--- | :--- |
| **Cameras** (`/api/v1/cameras`) | `GET/POST ""`, `GET/PUT/DELETE /{camera_id}`, `POST /{camera_id}/test`, `POST /{camera_id}/toggle-status`, `GET /streams/status`, `POST /{camera_id}/stream/start`, `POST /{camera_id}/stream/stop` |
| **Sites & Zones** (`/api/v1/sites`) | `GET/POST ""`, `PUT/DELETE /{site_id}`, `GET /{site_id}/summary`, `GET/POST /zones`, `PUT/DELETE /zones/{zone_id}`, `POST /zones/{zone_id}/assign-door/{door_id}` |
| **Dashboard** (`/api/v1/dashboard`) | `GET /stats`, `GET /recent-logs`, `GET /ai-engine`, `GET /analytics` |

### 2.9 Access Logs, Reports, Audit, Notifications, Settings & System Logs
| Nhóm Router | Các Endpoint chính |
| :--- | :--- |
| **Access Logs** (`/api/v1/access-logs`) | `GET ""`, `GET /my` (chỉ trả log của chính user đang đăng nhập), `GET /{log_id}`, `GET /export` (CSV an toàn chống CSV Formula Injection) |
| **Reports** (`/api/v1/reports`) | `GET /summary`, `GET /export`, `GET /attendance`, `GET /attendance/export`, `GET /attendance/summary` (+ `/export`), `GET /attendance/matrix` (+ `/export`), `GET/PUT /attendance/policy`, `GET /attendance/employee/{employee_id}`, `POST /attendance/adjustments`, `DELETE /attendance/adjustments/{adj_id}`, `GET /security-risk` (+ `/export`), `GET /sla-compliance` (+ `/export`) |
| **Audit Logs** (`/api/v1/audit`) | `GET ""`, `GET /export`, `GET /export-signed` (xuất gói kiểm toán ký số HMAC), `POST /verify-signature` (xác minh tính toàn vẹn gói audit) |
| **Notifications** (`/api/v1/notifications`) | `GET/POST ""`, `POST /{notification_id}/read`, `POST /read-all`, `DELETE /{notification_id}` |
| **Settings** (`/api/v1/settings`) | `GET ""`, `PUT ""` (ngưỡng AI, chấm công, cấu hình chung) |
| **System Logs** (`/api/v1/system-logs`) | `GET ""`, `GET /diagnostics`, `GET /retention/stats`, `POST /retention/run` |

---

## 3. AI Service API (`:8001`)

Tất cả các endpoint trừ `/health` yêu cầu header `X-Internal-Service-Key`.

| Method | Endpoint | Mô tả |
| :--- | :--- | :--- |
| `GET` | `/health` | Trạng thái mô hình detector/recognizer (`arcface_512d` / `sface_128d`) và `liveness_service` |
| `POST` | `/detection/detect` | Phát hiện khuôn mặt, bounding box, 5 điểm landmark và `face_count` |
| `POST` | `/embedding/extract` | Trích xuất vector embedding chuẩn hóa L2 từ ảnh khuôn mặt đơn |
| `POST` | `/recognition/pipeline` | Chạy đầy đủ pipeline: Detection -> Quality Gate -> **Fail-Closed PAD (Single + Temporal `frames_base64`)** -> Alignment -> Embedding Extraction. Khi phát hiện spoof, trả `is_live: false`, `liveness_reason`, và **`embedding: []`** |

---

## 4. Device Service API (`:8002`)

Tất cả các endpoint trừ `/health` yêu cầu header `X-Internal-Service-Key`.

| Method | Endpoint | Mô tả |
| :--- | :--- | :--- |
| `GET` | `/health` | Trạng thái chế độ (`SIMULATION` / `HTTP_RELAY` / `MQTT`), `fail_safe`, số lượng cửa quản lý |
| `POST` | `/doors/{door_id}/unlock` | Kích hoạt relay mở cửa với `duration` & `auto_relock` |
| `POST` | `/doors/{door_id}/lock` | Khóa relay cửa ngay lập tức |
| `POST` | `/doors/emergency/evacuate` | Mở khẩn cấp danh sách `door_ids` (`auto_relock=False`) |
| `POST` | `/doors/emergency/lockdown` | Khóa cứng khẩn cấp danh sách `door_ids` |
| `POST` | `/doors/emergency/reset` | Đặt lại trạng thái khóa mặc định cho danh sách `door_ids` |
| `GET` | `/doors/telemetry` | Lấy telemetry toàn bộ thiết bị relay |
| `GET` | `/doors/{door_id}/telemetry` | Lấy telemetry của một cửa cụ thể |
| `POST` | `/sensors/event` | Tiếp nhận sự kiện cảm biến từ mạch phần cứng (`OPEN`, `CLOSE`, `HELD`, `FORCE`, `RESET_ALARM`) và chuyển tiếp về Backend `/api/v1/doors/{door_id}/hardware-event` |

---

## 5. Giao thức WebSocket Thời gian thực (`ws://localhost:8000/ws/events`)

Client kết nối với cookie phiên hoặc token. Mọi thông điệp JSON đều có cấu trúc:

```json
{
  "type": "RECOGNITION_EVENT",
  "data": { ... },
  "timestamp": "2026-12-17T08:30:00Z"
}
```

### Danh sách loại sự kiện (`type`)
| Sự kiện (`type`) | Nguồn phát | Mục đích cập nhật UI |
| :--- | :--- | :--- |
| `RECOGNITION_EVENT` | `/api/v1/recognition/verify` | Cập nhật live feed nhận diện, hiển thị trạng thái 6 chuẩn & điểm Cosine/Liveness |
| `DOOR_UPDATE` | `/api/v1/doors/*` | Đồng bộ trạng thái khóa/mở cửa trên toàn bộ màn hình giám sát |
| `VIRTUAL_DOOR_STATE_CHANGE` | `VirtualDoorManager` | Cập nhật chuyển pha `LOCKED` / `UNLOCKED` / `HELD_OPEN` / `FORCED_OPEN` / `EMERGENCY_*` |
| `ALERT_NEW` | `AlertEngine` | Bật cảnh báo mới (ví dụ: P1 `BIOMETRIC_SPOOF`, P1 `DOOR_FORCED_OPEN`) |
| `ALERT_UPDATED` | `/api/v1/alerts/*` | Cập nhật trạng thái `ACKNOWLEDGED` / `RESOLVED` / `occurrence_count` |
| `ALERT_ESCALATED` | `AlertEscalationWorker` | Thông báo sự cố quá hạn SLA đã leo thang L1/L2 |
| `FACE_REGISTERED` | `/api/v1/faces/enroll` | Cập nhật danh sách hồ sơ khuôn mặt ngay lập tức |
| `USER_CREATED` / `USER_UPDATED` / `USER_DELETED` | `/api/v1/users/*` | Đồng bộ bảng nhân sự giữa nhiều tab quản trị |
