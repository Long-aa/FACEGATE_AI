# 🏗️ Kiến Trúc Hệ Thống & Bảo Mật — FaceGate AI

> **Phiên bản:** 2.0 | **Kiến trúc:** Microservices + Zero-Trust Fail-Closed PACS

---

## 1. Kiến trúc tổng thể

FaceGate AI được thiết kế theo mô hình **4 Microservices độc lập** kết hợp **PostgreSQL** và **Redis**, tách biệt rõ ràng tầng giao diện thời gian thực, tầng nghiệp vụ & kiểm soát truy cập, tầng suy luận thị giác máy tính (AI), và tầng điều khiển thiết bị phần cứng (IoT Relay/Sensor).

```mermaid
flowchart TB
    User["Người dùng / Bảo vệ / Admin\n(Browser + Webcam)"]
    IPCam["Camera IP / RTSP\n(24/7 Stream)"]

    subgraph FE["Frontend (:3000)"]
        Next["Next.js 16.3 + React 19 + TS\nMediaPipe 478D Head Pose & Live HUD"]
    end

    subgraph BE["Backend Core (:8000)"]
        API["FastAPI REST API (/api/v1/*)\nJWT Auth + RBAC + Zero-Trust Verify"]
        WS["WebSocket Broker (/ws/events)"]
        VDM["VirtualDoorManager\n(Door State Machine)"]
        AlertEng["Alert SLA Engine (P1-P4)\n+ AlertWatchdog"]
        RTSP["RTSPStreamManager\n(OpenCV Headless Worker)"]
        LocalAI["LocalFaceEngine\n(Fail-Safe YuNet+SFace+PAD)"]
    end

    subgraph AI["AI Microservice (:8001)"]
        Det["YuNet / SCRFD Detection"]
        PAD["Multi-Signal Passive & Temporal PAD\n(+ MiniFASNet optional)"]
        Emb["SFace 128D / ArcFace 512D\n(L2 Normalized)"]
    end

    subgraph DEV["Device Service (:8002)"]
        Relay["RelayDriverManager\n(SIMULATION / HTTP_RELAY / MQTT)"]
        Sensor["Door Contact / Tamper Gateway"]
    end

    PG[("PostgreSQL 18 (:5432)\nfacegate_ai")]
    Redis[("Redis (:6379)\nPub/Sub & Throttler")]
    ExtNotif["Telegram / Webhook Alerts"]

    User -->|HTTP / WebSocket| Next
    Next -->|REST + JWT Cookie/Bearer| API
    Next <-->|Realtime Events| WS
    IPCam -->|RTSP Frame| RTSP
    RTSP --> API

    API -->|X-Internal-Service-Key| AI
    API -.->|Fail-Safe khi :8001 offline| LocalAI
    API --> PG
    API --> AlertEng
    API --> VDM
    VDM -->|X-Internal-Service-Key| Relay
    Sensor -->|POST /doors/{id}/hardware-event| API
    AlertEng --> ExtNotif
    WS <--> Redis
    AlertEng <--> Redis
```

---

## 2. Trách nhiệm từng thành phần

### 2.1 Frontend (`frontend/`, Port `3000`)
- Giao diện quản trị & vận hành thời gian thực bằng **Next.js 16.3 (Turbopack)**, **React 19**, **TypeScript**.
- Chạy **MediaPipe FaceLandmarker (478D)** ngay trên trình duyệt để:
  - Hướng dẫn đăng ký khuôn mặt **5 góc độ** (`headPoseService.ts`: Nhìn thẳng, Trái, Phải, Ngửa, Cúi) với lọc mượt Median + EMA và kiểm tra ánh sáng, khoảng cách, che khuất.
  - Theo dõi khung bao khuôn mặt mượt trên màn hình `/recognition`, thu thập **chuỗi nhiều khung hình liên tiếp** (`frames_base64`) và theo dõi vi chuyển động / chớp mắt (EAR) gửi về backend xác thực.
- Nhận sự kiện thời gian thực qua WebSocket (`useRealtimeEvents.ts`) và phát âm thanh cảnh báo đa kênh (`soundEngine.ts`).

### 2.2 Backend Core (`backend/`, Port `8000`)
- Đóng vai trò **điểm quyết định an ninh trung tâm (Policy Decision Point)**:
  - Điều phối quy trình xác thực 10 bước (`/api/v1/recognition/verify`).
  - Xác thực toàn vẹn HMAC-SHA256 của dữ liệu sinh trắc học, kiểm tra ngưỡng Cosine + L2 + Top1–Top2 Margin, xác thực `User.id`, `User.status`, và `AccessRule`.
  - Quản lý máy trạng thái cửa ảo (`virtual_door_service.py`) và chỉ phát lệnh mở rơ-le khi `status == "AUTHORIZED"`.
  - Chạy nền `AlertWatchdog` (giám sát quá hạn SLA, kiểm tra kết nối Camera/AI/Device) và `RTSPStreamManager` (nhận diện tự động từ camera IP).
  - Cung cấp báo cáo vận hành, chấm công HR, phân tích rủi ro an ninh, quản trị đa địa điểm/phân khu (`Site` → `Zone` → `Door`) và endpoint Prometheus `/metrics`.

### 2.3 AI Microservice (`ai-service/`, Port `8001`)
- Dịch vụ suy luận AI tách biệt, bảo vệ bằng `X-Internal-Service-Key` (so sánh hằng thời gian `hmac.compare_digest`).
- Dual-engine Deep CNN:
  1. Ưu tiên **InsightFace `buffalo_l`** (SCRFD + ArcFace 512D) nếu đã cài đặt.
  2. Mặc định sẵn sàng **OpenCV Zoo ONNX** (`face_detection_yunet_2023mar.onnx` + `face_recognition_sface_2021dec.onnx`, 128D).
- Tích hợp `LivenessService` chạy **trước** bước trích xuất embedding, chặn hoàn toàn ảnh giả mạo/màn hình/video.

### 2.4 Device Service (`device-service/`, Port `8002`)
- Cầu nối phần cứng điều khiển khóa điện từ / rơ-le và tiếp nhận tín hiệu cảm biến tiếp điểm cửa.
- Hỗ trợ 3 chế độ qua `DEVICE_MODE`:
  - `SIMULATION`: Mô phỏng trạng thái relay & tự khóa lại theo `duration`.
  - `HTTP_RELAY`: Gửi lệnh `POST` JSON tới bộ điều khiển ESP32/Controller IP.
  - `MQTT`: Phát lệnh mở/khóa theo `mqtt_topic` (`QoS=1`).
- Nguyên tắc **Fail-Safe**: Nếu mất kết nối phần cứng (`FAIL_SAFE_ON_DISCONNECT=True`), chốt khóa luôn duy trì `LOCKED`.

---

## 3. Máy trạng thái cửa (`VirtualDoorManager`)

```mermaid
stateDiagram-v2
    [*] --> LOCKED
    LOCKED --> UNLOCKING: AUTHORIZED / Manual Unlock
    UNLOCKING --> OPEN: Cảm biến DOOR_OPEN
    UNLOCKING --> LOCKED: Hết thời gian auto-relock
    OPEN --> LOCKED: Cảm biến DOOR_CLOSE
    OPEN --> HELD_OPEN_WARNING: Giữ mở quá ngưỡng (P2 Alert)
    HELD_OPEN_WARNING --> LOCKED: DOOR_CLOSE / RESET_ALARM
    LOCKED --> FORCED_OPEN_ALARM: Cảm biến DOOR_OPEN khi chốt khóa (P1 Alert)
    FORCED_OPEN_ALARM --> LOCKED: RESET_ALARM
    LOCKED --> EMERGENCY_UNLOCKED: EMERGENCY_EVACUATE (P1)
    LOCKED --> EMERGENCY_LOCKED: EMERGENCY_LOCKDOWN (P1)
    EMERGENCY_UNLOCKED --> LOCKED: EMERGENCY_RESET
    EMERGENCY_LOCKED --> LOCKED: EMERGENCY_RESET
```

- Mỗi cửa có bộ đếm thế hệ (`_generations[door_id]`) ngăn xung đột race-condition giữa timer tự khóa cũ và lệnh điều khiển mới.

---

## 4. Kiến trúc Bảo mật & Kiểm soát Truy cập (Security & RBAC)

| Lớp bảo vệ | Cơ chế triển khai | Vị trí mã nguồn |
| :--- | :--- | :--- |
| **Xác thực người dùng** | JWT HS256 phát hành đồng thời qua **HttpOnly Cookie** (`access_token`) & Bearer token; chống brute-force (`10 lần sai / 5 phút → HTTP 429`); thu hồi phiên tức thì qua JTI blacklist & `revoke_user_sessions` khi khóa/xóa tài khoản | `backend/app/api/v1/auth.py`, `backend/app/core/security.py` |
| **Phân quyền RBAC** | 4 nhóm vai trò chuẩn hóa: `ADMIN` (`*`), `SECURITY` (giám sát cửa/camera/cảnh báo/nhật ký), `STAFF` (chỉ tự xem hồ sơ, chấm công cá nhân & tự đăng ký mặt), `DEVICE`. Chống IDOR trên `/users`, `/faces`, `/notifications`, `/uploads` | `backend/app/core/security.py` |
| **Giao tiếp nội bộ** | Header `X-Internal-Service-Key` xác thực bằng `hmac.compare_digest` giữa Backend ↔ AI Service ↔ Device Service | `ai-service/app/main.py`, `device-service/app/main.py` |
| **Toàn vẹn sinh trắc học** | Chuẩn hóa L2 + chữ ký **HMAC-SHA256** gắn chặt `(user_id, employee_id, algo, embeddings)`; không lưu vector hình học yếu lên hồ sơ Deep CNN; không ghi raw vector vào log | `backend/app/models/face.py`, `backend/app/api/v1/recognition.py` |
| **Bảo vệ dữ liệu & SSRF** | Che mật khẩu RTSP với vai trò không phải `ADMIN`; kiểm tra URL từ xa chống SSRF (chặn loopback/private/link-local IP); làm sạch CSV chống Formula Injection (`=`, `+`, `-`, `@`) | `backend/app/core/utils.py`, `backend/app/api/v1/cameras.py` |
| **Bằng chứng & Lưu giữ** | Ảnh snapshot cảnh báo phục vụ qua endpoint bảo vệ `GET /uploads/{path}` (yêu cầu quyền `alerts:view` + chống path traversal); tự động dọn dẹp theo `SNAPSHOT_RETENTION_DAYS` | `backend/app/main.py`, `backend/app/services/retention_service.py` |

---

## 5. Hệ thống Cảnh báo Sự cố theo SLA (`AlertEngine`)

| Mức độ | SLA Tiếp nhận | SLA Xử lý | Kênh thông báo | Sự kiện tiêu biểu |
| :---: | :---: | :---: | :--- | :--- |
| **P1 (Critical)** | `30s` | `5 phút` | WebSocket, In-App, Telegram, Webhook | `SPOOF_DETECTED`, `FORCED_ENTRY`, `EMERGENCY_EVACUATE/LOCKDOWN`, vi phạm cửa `VAULT/SERVER` |
| **P2 (High)** | `2 phút` | `15 phút` | WebSocket, In-App, Telegram, Webhook | `ACCESS_DENIED`, `DOOR_HELD_OPEN`, `CAMERA_OFFLINE`, `AI_SERVICE_DOWN`, `P3` lặp lại ≥ 3 lần trong 120s |
| **P3 (Medium)** | `5 phút` | `30 phút` | WebSocket, In-App | `UNKNOWN`, `MULTIPLE_FACES`, `INACTIVE_USER` |
| **P4 (Low)** | `15 phút` | `24 giờ` | WebSocket | `LOW_CONFIDENCE`, `MANUAL_VERIFY` |

- Sự cố mức **P1 / P2** bắt buộc nhập ghi chú biên bản xử lý (tối thiểu 3 ký tự) khi đóng sự cố và không bị đóng hàng loạt bởi nút xác nhận nhanh.
