# Deployment & Operations Guide

Tài liệu hướng dẫn cài đặt môi trường phát triển cục bộ (Windows), triển khai bằng Docker Compose, cấu hình bảo mật Production, sao lưu dữ liệu và xử lý sự cố cho **FaceGate AI**.

---

## 1. Yêu cầu hệ thống

| Thành phần | Phiên bản tối thiểu | Ghi chú |
| :--- | :--- | :--- |
| **OS** | Windows 10/11 hoặc Ubuntu 22.04+ | Hỗ trợ cả chạy trực tiếp (`.venv`) và Docker |
| **Python** | `3.11+` | Dùng riêng môi trường ảo cho `backend` và `ai-service` |
| **Node.js** | `20 LTS+` | Chạy Frontend Next.js 16 (Turbopack) |
| **PostgreSQL** | `16+` (hiện vận hành `18`) | Nên dùng image `pgvector/pgvector:pg16` khi triển khai Docker |
| **Redis** | `7.x` (tùy chọn) | Pub/Sub WebSocket đa instance & throttle cảnh báo (tự fallback RAM cục bộ nếu không có) |
| **Camera** | Webcam USB hoặc IP Camera RTSP | Độ phân giải tối thiểu `720p` để đạt ngưỡng chất lượng AI |

---

## 2. Biến môi trường cốt lõi

### 2.1 Backend (`backend/.env`)
```env
DATABASE_URL=postgresql://postgres:your_password@localhost:5432/facegate_ai
SECRET_KEY=replace-with-strong-64-char-random-secret
INTERNAL_SERVICE_KEY=replace-with-shared-internal-key
AI_SERVICE_URL=http://localhost:8001
DEVICE_SERVICE_URL=http://localhost:8002
REDIS_URL=redis://localhost:6379
DEBUG=False
ALLOWED_ORIGINS=["http://localhost:3000","http://127.0.0.1:3000"]
```

### 2.2 AI Service (`ai-service/.env`)
```env
INTERNAL_SERVICE_KEY=replace-with-shared-internal-key
MODELS_DIR=./models
REDIS_URL=redis://localhost:6379
DEBUG=False
ALLOWED_ORIGINS=["http://localhost:8000","http://localhost:3000"]
```

### 2.3 Device Service (`device-service/.env`)
```env
INTERNAL_SERVICE_KEY=replace-with-shared-internal-key
BACKEND_URL=http://localhost:8000
DEVICE_MODE=SIMULATION
FAIL_SAFE_ON_DISCONNECT=True
```
> `DEVICE_MODE` hỗ trợ 3 chế độ: `SIMULATION` (mô phỏng), `HTTP_RELAY` (gửi lệnh HTTP tới mạch relay mạng), `MQTT` (gửi lệnh qua MQTT broker).

### 2.4 Frontend (`frontend/.env.local`)
```env
NEXT_PUBLIC_API_URL=http://localhost:8000
NEXT_PUBLIC_AI_SERVICE_URL=http://localhost:8001
NEXT_PUBLIC_WS_URL=ws://localhost:8000
```

---

## 3. Khởi chạy cục bộ trên Windows (Local Development)

### 3.1 Chuẩn bị cơ sở dữ liệu
Tạo database `facegate_ai` trên PostgreSQL, sau đó khởi tạo bảng và dữ liệu mẫu:

```powershell
# Khởi tạo bảng từ SQLAlchemy / schema
.\backend\.venv\Scripts\python.exe backend\app\db\init_db.py

# Nạp dữ liệu mẫu (roles, admin mặc định, cửa, chính sách SLA P1-P4)
.\backend\.venv\Scripts\python.exe backend\app\db\seed.py
```

Hoặc nạp trực tiếp bằng `psql`:
```powershell
psql -U postgres -d facegate_ai -f database\schema.sql
```

### 3.2 Khởi chạy nhanh toàn bộ 4 dịch vụ
Chạy kịch bản đã được cấu hình sẵn môi trường ảo `.venv`:
```powershell
.\start_system.bat
```

### 3.3 Hoặc chạy thủ công từng dịch vụ (4 cửa sổ PowerShell riêng)
```powershell
# Terminal 1 — Backend API (:8000)
Set-Location backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# Terminal 2 — AI Service (:8001)
Set-Location ai-service
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8001

# Terminal 3 — Device Service (:8002)
Set-Location device-service
python -m uvicorn app.main:app --host 0.0.0.0 --port 8002

# Terminal 4 — Frontend Web App (:3000)
Set-Location frontend
npm run dev
```

### 3.4 Nạp mô hình AI (ONNX)
Thư mục `ai-service/models/` cần có sẵn 2 file OpenCV ONNX mặc định:
- `face_detection_yunet_2023mar.onnx`
- `face_recognition_sface_2021dec.onnx`

Tùy chọn nâng cao độ chính xác / PAD:
- **InsightFace `buffalo_l` (`arcface_512d`)**: tự động kích hoạt khi gói `insightface` + `onnxruntime` được cài đặt.
- **MiniFASNetV2 ONNX**: đặt file model vào `ai-service/models/` để kích hoạt suy luận CNN Anti-Spoofing song song với Passive & Temporal PAD.

---

## 4. Triển khai bằng Docker Compose

Dự án cung cấp 3 cấu hình Docker Compose tại thư mục gốc:
- [`docker-compose.yml`](../../docker-compose.yml): Triển khai chuẩn gồm 6 container (`frontend`, `backend`, `ai-service`, `device-service`, `postgres`, `redis`).
- [`docker-compose.dev.yml`](../../docker-compose.dev.yml): Môi trường phát triển có mount mã nguồn.
- [`docker-compose.ha.yml`](../../docker-compose.ha.yml): Triển khai sẵn sàng cao (High Availability) với nhiều replica và Redis Pub/Sub.

```powershell
# Build và khởi chạy toàn bộ cụm dịch vụ
docker compose up -d --build

# Kiểm tra trạng thái healthcheck của các container
docker compose ps

# Xem log thời gian thực của backend và ai-service
docker compose logs -f backend ai-service
```

---

## 5. Checklist Bảo mật Production (Security Hardening)

Trước khi đưa hệ thống vào vận hành thực tế, **bắt buộc** hoàn thành các mục sau:

- [ ] **Đổi toàn bộ khóa mặc định**: Sinh mới `SECRET_KEY` (>= 64 ký tự ngẫu nhiên), `INTERNAL_SERVICE_KEY` (đồng bộ giữa Backend, AI Service và Device Service) và mật khẩu `POSTGRES_PASSWORD`.
- [ ] **Tắt chế độ Debug**: Đặt `DEBUG=False` trên cả Backend và AI Service (tự động tắt `/docs` & `/redoc` công khai).
- [ ] **Bắt buộc HTTPS/TLS**: Đặt Reverse Proxy (Nginx / Caddy / Traefik) trước `:3000` và `:8000` để cấp chứng chỉ TLS (bắt buộc để trình duyệt cấp quyền truy cập `getUserMedia` camera trên IP mạng LAN/Internet).
- [ ] **Cô lập mạng nội bộ**: Không mở cổng `:8001` (AI Service), `:8002` (Device Service), `:5432` (PostgreSQL) và `:6379` (Redis) ra ngoài Internet; chỉ cho phép giao tiếp nội bộ trong `facegate-network`.
- [ ] **Cập nhật CORS chính xác**: Chỉ liệt kê đúng tên miền Frontend trong `ALLOWED_ORIGINS`.
- [ ] **Đổi mật khẩu tài khoản Admin mặc định** ngay sau lần đăng nhập đầu tiên.
- [ ] **Kiểm tra nâng cấp hồ sơ cũ**: Gọi `POST /api/v1/faces/upgrade-embeddings` hoặc yêu cầu đăng ký lại các hồ sơ khuôn mặt cũ để đảm bảo 100% dùng Deep CNN + chữ ký `HMAC-SHA256` v3.

---

## 6. Giám sát, Sao lưu & Bảo trì

### 6.1 Healthcheck & Metrics
- Backend Health: `GET http://localhost:8000/health`
- AI Service Health: `GET http://localhost:8001/health`
- Device Service Health: `GET http://localhost:8002/health`
- Prometheus Metrics: `GET http://localhost:8000/metrics`

### 6.2 Sao lưu & Khôi phục PostgreSQL
```powershell
# Sao lưu định kỳ
pg_dump -U postgres -F c -f facegate_backup_$(Get-Date -Format 'yyyyMMdd_HHmm').dump facegate_ai

# Khôi phục từ bản sao lưu
pg_restore -U postgres -d facegate_ai --clean --if-exists facegate_backup_20261217_0800.dump
```

> **Lưu ý quan trọng khi sao lưu:** Nếu khôi phục DB sang máy chủ mới mà thay đổi `SECRET_KEY`, toàn bộ `integrity_hash` trong `face_profiles` sẽ không khớp với khóa mới. Hãy giữ nguyên `SECRET_KEY` (trong hệ thống quản lý secret) hoặc chạy quy trình tái đăng ký / tái ký hồ sơ khuôn mặt.

---

## 7. Bảng xử lý sự cố thường gặp (Troubleshooting)

| Triệu chứng / Lỗi | Nguyên nhân phổ biến | Cách khắc phục |
| :--- | :--- | :--- |
| **`TypeError: Failed to fetch` khi đăng nhập tại `/login`** | Backend API (`:8000`) chưa chạy hoặc `NEXT_PUBLIC_API_URL` trỏ sai địa chỉ | Kiểm tra `http://localhost:8000/health`; khởi chạy Backend bằng `.\backend\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000` |
| **Nhận diện báo `SPOOF_DETECTED` với ảnh thật** | Ánh sáng quá tối/ngược sáng, camera mờ (`lap_raw < 15`), hoặc gửi ảnh tĩnh duy nhất không có vi chuyển động | Cải thiện ánh sáng mặt (`luma` 40–230), đảm bảo camera rõ nét và Frontend gửi kèm `frames_base64` tuần tự |
| **Đăng ký khuôn mặt trả `HTTP 409 Conflict`** | Khuôn mặt này đã được đăng ký cho một tài khoản khác (chống trùng lặp chéo tài khoản) | Kiểm tra danh sách `/face-registration`, xóa hoặc cập nhật đúng hồ sơ của nhân viên sở hữu |
| **AI Service (`:8001`) offline** | Container hoặc tiến trình `:8001` dừng đột ngột | Backend tự chuyển sang `local_face_engine.py` (nếu `cv2` & ONNX có sẵn). Nếu không, hệ thống **fail-closed** (khóa an toàn) — hãy khởi động lại `:8001` |
| **Hồ sơ cũ không nhận diện được sau khi nâng cấp** | Hồ sơ cũ dùng định dạng `geom_v2_128d` hoặc thiếu `HMAC-SHA256` v3 | Gọi `POST /api/v1/faces/upgrade-embeddings` (Admin) hoặc đăng ký lại 5 góc mặt |
| **Trình duyệt không mở được Camera qua IP LAN** | Trình duyệt chặn `navigator.mediaDevices.getUserMedia` trên HTTP không phải `localhost` | Truy cập qua `http://localhost:3000` khi phát triển cục bộ hoặc bật HTTPS cho triển khai LAN/Production |
