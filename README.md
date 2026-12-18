# 🚪 FACEGATE AI — HỆ THỐNG KIỂM SOÁT RA VÀO BẰNG NHẬN DIỆN KHUÔN MẶT

<div align="center">

**Zero-Trust Smart Face Recognition Access Control System**

> *Đồ án Chuyên ngành — Công nghệ Phần mềm*

| Thông tin | Chi tiết |
| :--- | :--- |
| **Sinh viên** | Trương Văn Long |
| **MSSV** | 20233089 |
| **Trường** | Đại học Công nghệ Đông Á (EAUT) |
| **Khoa** | Công nghệ Thông tin |
| **Chuyên ngành** | Công nghệ Phần mềm |
| **Năm học** | 2025 – 2026 |

![Python](https://img.shields.io/badge/Python-3.14-blue?logo=python)
![FastAPI](https://img.shields.io/badge/FastAPI-0.111-009688?logo=fastapi)
![Next.js](https://img.shields.io/badge/Next.js-16.3-black?logo=next.js)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18-336791?logo=postgresql)
![OpenCV](https://img.shields.io/badge/OpenCV-5.0-red?logo=opencv)

</div>

---

## 📋 Mục lục

1. [Tổng quan hệ thống](#1-tổng-quan-hệ-thống)
2. [Kiến trúc Microservices](#2-kiến-trúc-microservices)
3. [Quy trình nhận diện 10 bước & 6 trạng thái chuẩn hóa](#3-quy-trình-nhận-diện-10-bước--6-trạng-thái-chuẩn-hóa)
4. [Thuật toán AI, Chống giả mạo (PAD) & Bảo mật sinh trắc học](#4-thuật-toán-ai-chống-giả-mạo-pad--bảo-mật-sinh-trắc-học)
5. [Quy trình đăng ký khuôn mặt đa góc](#5-quy-trình-đăng-ký-khuôn-mặt-đa-góc)
6. [Cơ sở dữ liệu & Tính toàn vẹn dữ liệu](#6-cơ-sở-dữ-liệu--tính-toàn-vẹn-dữ-liệu)
7. [Các tính năng quản trị doanh nghiệp](#7-các-tính-năng-quản-trị-doanh-nghiệp)
8. [Cấu trúc thư mục dự án](#8-cấu-trúc-thư-mục-dự-án)
9. [Hướng dẫn cài đặt & Khởi chạy](#9-hướng-dẫn-cài-đặt--khởi-chạy)
10. [Danh sách API Endpoints chính](#10-danh-sách-api-endpoints-chính)
11. [Kiểm thử tự động](#11-kiểm-thử-tự-động)
12. [Định hướng phát triển](#12-định-hướng-phát-triển)

---

## 1. Tổng quan hệ thống

**FaceGate AI** là hệ thống kiểm soát ra vào thông minh (Physical Access Control System — PACS) ứng dụng Deep Learning nhận diện khuôn mặt kết hợp chống giả mạo đa tín hiệu (**Presentation Attack Detection — PAD**), thiết kế theo nguyên tắc **Zero-Trust / Fail-Closed**:

> **Nguyên tắc an ninh cốt lõi**: Chỉ mở khóa cửa và kích hoạt rơ-le khi khuôn mặt vượt qua đầy đủ kiểm tra chất lượng, kiểm tra chống giả mạo, đạt ngưỡng tương đồng nghiêm ngặt (cả Cosine Similarity lẫn khoảng cách L2 và biên phân tách Top1–Top2), xác thực tính toàn vẹn HMAC của hồ sơ, và tài khoản đang ở trạng thái `ACTIVE` có quyền đi qua cửa tại khung giờ hiện tại. Mọi trường hợp không chắc chắn đều bị từ chối và giữ khóa an toàn.

### Tính năng nổi bật
- **Nhận diện Deep CNN chuẩn hóa L2**: Hỗ trợ song song **InsightFace (SCRFD + ArcFace 512D)** và **OpenCV Zoo ONNX (YuNet + SFace 128D)**, kèm động cơ dự phòng nội bộ an toàn khi AI Service tạm ngắt kết nối.
- **Chống giả mạo đa lớp (Face Anti-Spoofing — PAD)**: Chạy **trước** bước so khớp danh tính; phát hiện ảnh in mờ/trắng đen, màn hình điện thoại/máy tính bảng (Moiré FFT, lưới subpixel, chói sáng phản quang, ánh xanh đèn nền, viền khung thiết bị) và ảnh/video tĩnh đóng băng đa khung hình.
- **Đăng ký khuôn mặt 5 góc độ có hướng dẫn**: Hướng dẫn trực quan theo thời gian thực bằng MediaPipe 478D Head Pose (Nhìn thẳng, Nghiêng trái, Nghiêng phải, Ngửa nhẹ, Cúi nhẹ), kiểm tra chất lượng, chống giả mạo khi đăng ký, chống trùng lặp khuôn mặt giữa các tài khoản (`HTTP 409 Conflict`).
- **Toàn vẹn dữ liệu sinh trắc học (HMAC-SHA256)**: Mỗi `FaceProfile` được ràng buộc chặt với `(user_id, employee_id, algo, embeddings)` bằng chữ ký HMAC-SHA256 để chống tráo đổi hoặc chỉnh sửa trái phép trong CSDL.
- **Điều khiển cửa & phần cứng rơ-le**: Máy trạng thái cửa ảo (`VirtualDoorManager`) kết nối `Device Service` hỗ trợ `SIMULATION`, `HTTP_RELAY` (ESP32/Controller), và `MQTT`, kèm chế độ sơ tán/phong tỏa khẩn cấp và cảnh báo phá khóa/giữ cửa quá lâu.
- **Giám sát thời gian thực & Quản trị doanh nghiệp**: WebSocket real-time, hệ thống cảnh báo sự cố theo SLA (`P1–P4`), chấm công HR theo ca/ma trận tháng, báo cáo rủi ro an ninh, quản lý đa địa điểm/phân khu (`Site` / `Zone`), và phân quyền RBAC + JWT HttpOnly Cookie.

---

## 2. Kiến trúc Microservices

```
                     ┌──────────────────────────────────────┐
                     │       NGƯỜI DÙNG / QUẢN TRỊ VIÊN     │
                     │     Trình duyệt Web + Webcam / IP    │
                     └──────────────────┬───────────────────┘
                                        │ HTTP / WebSocket (/ws/events)
                     ┌──────────────────▼───────────────────┐
                     │          FRONTEND SERVICE            │
                     │   Next.js 16.3 + React 19 + TS       │
                     │   Port: 3000                         │
                     │   MediaPipe FaceLandmarker (478D)    │
                     └──────────────────┬───────────────────┘
                                        │ REST API + JWT Cookie/Bearer
                     ┌──────────────────▼───────────────────┐
                     │           BACKEND SERVICE            │
                     │   FastAPI + SQLAlchemy 2.0 (Python)  │
                     │   Port: 8000                         │
                     │   Zero-Trust Verify, RBAC, SLA, HR   │
                     └───┬──────────────┬───────────────┬───┘
                         │              │               │
        X-Internal-Key   │              │ SQL           │ X-Internal-Key
      ┌──────────────────▼───┐  ┌───────▼────────┐  ┌───▼──────────────────┐
      │     AI SERVICE       │  │   POSTGRESQL   │  │    DEVICE SERVICE    │
      │  FastAPI + OpenCV 5  │  │  Port: 5432    │  │  FastAPI + asyncio   │
      │  Port: 8001          │  │  facegate_ai   │  │  Port: 8002          │
      │  YuNet + SFace 128D  │  │  (ARRAY/JSONB/ │  │  Relay Driver:       │
      │  ArcFace 512D (opt)  │  │   pgvector)    │  │  SIM / HTTP / MQTT   │
      │  Multi-Signal PAD    │  │  + Redis :6379 │  │  Sensor Gateway      │
      └──────────────────────┘  └────────────────┘  └──────────────────────┘
```

### Bảng dịch vụ và cổng mặc định

| Dịch vụ | Công nghệ | Cổng | Đường dẫn kiểm tra |
| :--- | :--- | :---: | :--- |
| **Frontend** | Next.js 16.3.2 (Turbopack), React 19, TypeScript | `3000` | http://localhost:3000 |
| **Backend API** | FastAPI, SQLAlchemy 2.0, Pydantic v2, JWT + RBAC | `8000` | http://localhost:8000/health |
| **AI Service** | FastAPI, OpenCV 5.0 ONNX (YuNet + SFace), InsightFace, ONNX Runtime | `8001` | http://localhost:8001/health |
| **Device Service** | FastAPI, HTTP/MQTT Relay Driver, Door Contact Sensor | `8002` | http://localhost:8002/health |
| **PostgreSQL** | PostgreSQL 18 (`facegate_ai`) | `5432` | `scripts/verify_db.py` |
| **Redis** *(tùy chọn)* | Redis Pub/Sub & Rate-Limit Throttling (có fallback local) | `6379` | — |

---

## 3. Quy trình nhận diện 10 bước & 6 trạng thái chuẩn hóa

### 3.1 Luồng xác thực 10 bước (Zero-Trust Pipeline)

```
 [1] Camera thu nhận khung hình chính + chuỗi khung hình liên tiếp (frames_base64)
       │
       ▼
 [2] Phát hiện khuôn mặt (YuNet / SCRFD)
       ├── 0 khuôn mặt  ──► UNKNOWN (Cửa khóa)
       └── >1 khuôn mặt ──► ACCESS_DENIED / MULTIPLE_FACES (Cửa khóa + Cảnh báo)
       │
       ▼
 [3] Kiểm tra chất lượng & Căn chỉnh 5 điểm mốc (Face Alignment)
       • Kích thước mặt ≥ 64px, độ sáng ∈ [40, 230], độ nét Laplacian ≥ 22, góc yaw/roll
       │
       ▼
 [4] Kiểm tra chống giả mạo — Anti-Spoofing / PAD (CHẠY TRƯỚC KHI SO KHỚP!)
       • Passive PAD (Moiré FFT, Pixel-Grid, Glare, Chromaticity, DoG, Bezel)
       • Temporal Multi-Frame PAD + Client Blink/Micro-Motion
       └── Phát hiện giả mạo ──► SPOOF_DETECTED (Không trích xuất/so khớp danh tính,
                                  Cửa khóa, Cảnh báo P1 ngay lập tức!)
       │
       ▼
 [5] Trích xuất Face Embedding bằng Deep CNN & Chuẩn hóa L2 (||v||₂ = 1.0)
       • Không bao giờ fallback về vector hình học yếu khi có ảnh camera
       │
       ▼
 [6] Kiểm tra toàn vẹn HMAC-SHA256 & So khớp độc lập theo không gian vector
       • Bỏ qua mọi hồ sơ bị sửa đổi / sai chủ sở hữu
       • Tính Cosine Similarity + Khoảng cách Euclidean L2 + Đồng thuận Centroid/Pose
       │
       ▼
 [7] Đánh giá ngưỡng nghiêm ngặt & Biên phân tách Top1–Top2
       ├── sim < low_conf_floor                         ──► UNKNOWN
       ├── low_conf_floor ≤ sim < effective_threshold   ──► LOW_CONFIDENCE
       ├── Top1 − Top2 < min_margin (mơ hồ 2 người)    ──► LOW_CONFIDENCE (Cửa khóa)
       └── Đạt ngưỡng Cosine + L2 + Margin              ──► Ứng viên hợp lệ
       │
       ▼
 [8] Xác thực User ID, Trạng thái tài khoản, Đa khung hình & Quyền cửa
       ├── user.status ≠ ACTIVE                         ──► INACTIVE_USER
       ├── Chưa đủ số khung hình xác nhận liên tiếp     ──► Chờ xác nhận (Cửa khóa)
       ├── Chất lượng ảnh / vùng xám dưới chuẩn         ──► LOW_CONFIDENCE
       └── Không có AccessRule / sai ngày hoặc khung giờ──► ACCESS_DENIED
       │
       ▼
 [9] CHỈ KHI ĐẠT TOÀN BỘ [1..8] ──► AUTHORIZED ──► Mở khóa cửa & Kích hoạt Relay
       │
       ▼
[10] Ghi lịch sử AccessLog (cosine_score & face_distance thực) + Broadcast WebSocket
```

### 3.2 Sáu trạng thái xác thực chuẩn hóa (`VerifyResponse.status`)

| Trạng thái (`status`) | Mở cửa? | Ý nghĩa & Hành động hệ thống |
| :--- | :---: | :--- |
| **`AUTHORIZED`** | ✅ Có | Danh tính khớp chính xác, vượt qua PAD, tài khoản `ACTIVE`, có quyền mở cửa. Kích hoạt relay & đếm ngược tự khóa. |
| **`UNKNOWN`** | ❌ Khóa | Không phát hiện khuôn mặt hoặc không khớp bất kỳ hồ sơ nào trong hệ thống. Ghi log `is_unknown=true` & cảnh báo có throttle. |
| **`LOW_CONFIDENCE`** | ❌ Khóa | Độ tương đồng nằm dưới ngưỡng bảo mật, mơ hồ giữa 2 tài khoản (`Top1 − Top2 < margin`), hoặc chất lượng ảnh quá mờ/tối/nhỏ. |
| **`SPOOF_DETECTED`** | ❌ Khóa | Phát hiện giả mạo (ảnh in, màn hình điện thoại/tablet, video quay sẵn, khung hình tĩnh). Chặn trước khi khớp danh tính & tạo sự cố **P1 Critical**. |
| **`INACTIVE_USER`** | ❌ Khóa | Khuôn mặt khớp nhưng tài khoản đang bị khóa/vô hiệu hóa (`LOCKED`, `INACTIVE`, `BLOCKED`, `WAITING`, `DRAFT`). |
| **`ACCESS_DENIED`** | ❌ Khóa | Tài khoản hợp lệ nhưng không có quyền qua cửa mục tiêu, ngoài khung giờ/ngày cho phép, hoặc có nhiều khuôn mặt cùng lúc. |

---

## 4. Thuật toán AI, Chống giả mạo (PAD) & Bảo mật sinh trắc học

### 4.1 Mô hình phát hiện & trích xuất đặc trưng khuôn mặt

| Ưu tiên | Động cơ AI | Chiều Vector | Chuẩn hóa | Ngưỡng Cosine mặc định | Biên Top1–Top2 |
| :---: | :--- | :---: | :---: | :---: | :---: |
| **1** | **InsightFace `buffalo_l`** (SCRFD + ArcFace) | `512D` | L2 Unit Vector | `[0.55 – 0.72]` | `≥ 0.08` |
| **2** | **OpenCV Zoo ONNX** (YuNet 2023 + SFace 2021) | `128D` | L2 Unit Vector | `[0.50 – 0.68]` (mặc định `0.51`) | `≥ 0.08` |

> **Công thức toán học cốt lõi:**
> - **L2 Normalization**: $\hat{\mathbf{v}} = \frac{\mathbf{v}}{\|\mathbf{v}\|_2}$ đảm bảo $\|\hat{\mathbf{v}}\|_2 = 1$.
> - **Cosine Similarity**: $\text{sim}(\hat{\mathbf{a}}, \hat{\mathbf{b}}) = \hat{\mathbf{a}} \cdot \hat{\mathbf{b}} \in [-1, 1]$.
> - **Khoảng cách Euclidean (L2)**: $d(\hat{\mathbf{a}}, \hat{\mathbf{b}}) = \sqrt{2(1 - \text{sim})}$, đồng thời kiểm tra $d \le d_{\max}$.
> - **Đồng thuận đa góc (chống phình FAR)**: Thay vì lấy `max()` mù quáng trên 5 góc (dễ nhận nhầm người lạ qua 1 góc nhiễu), hệ thống yêu cầu độ tương đồng với **centroid** đạt tối thiểu $\tau - 0.08$, sau đó tính điểm tổ hợp `0.55 × centroid_sim + 0.45 × best_pose_sim`.

### 4.2 Cơ chế chống giả mạo đa tầng (Face Anti-Spoofing — PAD)

Hệ thống kết hợp **Server-side Passive & Temporal PAD** (`ai-service/app/services/liveness_service.py`) với **Client-side Temporal/Active Liveness** (`frontend/src/lib/recognitionPipeline.ts`) và **MiniFASNet ONNX** (khi có file weights `models/minifasnet/2.7_80x80_MiniFASNetV2.onnx`):

| Kịch bản giả mạo | Tín hiệu phát hiện | Mã lý do (`spoof_reasons`) |
| :--- | :--- | :--- |
| **Ảnh in mờ / độ phân giải thấp** | Phương sai Laplacian thấp (`< 15.0`) + năng lượng DoG kết cấu da thấp | `BLURRY_OR_LOW_RES_PRINT`, `FLAT_PAPER_TEXTURE` |
| **Ảnh in trắng đen / bạc màu** | Độ bão hòa HSV & phương sai kênh màu YCrCb (Cr/Cb) phẳng bất thường | `GRAYSCALE_OR_WASHED_PRINT` |
| **Màn hình điện thoại / máy tính bảng** | Đỉnh phổ 2D FFT vùng tần số cao (vân Moiré) + tỷ số lưới subpixel | `MOIRE_SCREEN_PATTERN`, `SCREEN_PIXEL_GRID` |
| **Phản quang chói màn hình / giấy bóng** | Tỷ lệ điểm ảnh chói bão hòa thấp (`V ≥ 242, S ≤ 35`) vượt ngưỡng | `SPECULAR_SCREEN_GLARE` |
| **Ánh sáng xanh đèn nền màn hình** | Độ lệch kênh Blue vượt Red bất thường trên vùng da sáng | `SCREEN_BACKLIGHT_CAST` |
| **Viền điện thoại / mép giấy bao quanh mặt** | Phát hiện đường thẳng Canny + Hough tạo khung hình chữ nhật quanh ROI | `DEVICE_OR_PHOTO_BEZEL` |
| **Ảnh tĩnh / video đứng hình / chèn frame** | So sánh sai khác pixel đa khung hình liên tiếp + theo dõi chớp mắt/vi chuyển động | `STATIC_FROZEN_FRAME_REPLAY`, `LOW_TEMPORAL_LIVENESS_MOTION` |
| **Lỗi động cơ / ROI rỗng** | Cơ chế **Fail-Closed** tuyệt đối (`is_real = False, score = 0.0`) | `LIVENESS_ENGINE_UNAVAILABLE`, `EMPTY_FACE_ROI` |

---

## 5. Quy trình đăng ký khuôn mặt đa góc

1. **Kiểm tra điều kiện nhân viên (`GET /api/v1/faces/pre-check`)**: Xác thực định dạng mã NV (`EMP-xxxx`), tồn tại trong CSDL, chưa bị xóa, trạng thái không bị khóa, và chưa đăng ký trước đó (trừ khi quản trị viên cho phép ghi đè `overwrite=true`).
2. **Kiểm tra thiết bị Camera (`POST /api/v1/faces/verify-camera`)**: Kiểm tra quyền truy cập, trạng thái mở luồng và độ phân giải tối thiểu `640×480`.
3. **Thu nạp 5 góc khuôn mặt thời gian thực**: MediaPipe FaceLandmarker hướng dẫn nhân viên lần lượt giữ ổn định 5 tư thế:
   - `0°` Nhìn thẳng • `-15°` Nghiêng trái • `+15°` Nghiêng phải • `+10°` Ngửa nhẹ • `-10°` Cúi nhẹ.
   - Chụp ảnh gốc không lật gương để đồng bộ hướng với luồng nhận diện thực tế. Không còn fallback sinh vector giả theo `employee_id`.
4. **Trích xuất & Kiểm định trên Server (`POST /api/v1/faces/enroll`)**:
   - Đảm bảo đúng **1 khuôn mặt** trên từng ảnh (`face_count == 1`).
   - Bắt buộc vượt qua **kiểm tra chống giả mạo (PAD)** và **chất lượng ảnh** ở góc chính diện.
   - Kiểm tra **tính nhất quán trong phiên**: các góc nghiêng phải khớp cùng một người với ảnh chính diện (`≥ 0.40` SFace / `≥ 0.45` ArcFace).
   - Tính **centroid L2-normalized** và lưu danh sách toàn bộ vector từng góc.
5. **Chống trùng lặp danh tính giữa các tài khoản**: Đối chiếu cả centroid và toàn bộ pose mới với tất cả tài khoản `ACTIVE` khác (`SFace ≥ 0.48`, `ArcFace ≥ 0.58`) → từ chối với `HTTP 409 Conflict` nếu phát hiện trùng mặt.
6. **Lưu trữ độc lập kèm HMAC & Audit**: Ràng buộc chặt `user_id` + `employee_id`, ký `integrity_hash`, kích hoạt trạng thái `ACTIVE`, ghi `AuditLog` (`FACE_ENROLL` / `FACE_DELETE`) mà **không ghi log vector sinh trắc học thô**.

---

## 6. Cơ sở dữ liệu & Tính toàn vẹn dữ liệu

Hệ thống sử dụng **PostgreSQL** (`database/schema.sql` và `database/migrations/001..008`) với các bảng cốt lõi:

| Bảng | Vai trò |
| :--- | :--- |
| `users`, `roles`, `user_roles` | Tài khoản nhân sự, RBAC, soft-delete (`is_deleted`), trạng thái (`ACTIVE`, `WAITING`, `LOCKED`, `INACTIVE`, `BLOCKED`) |
| `face_profiles` | Lưu trữ độc lập 1:1 theo `user_id` (`UNIQUE`, `FK → users.id ON DELETE CASCADE`) và `employee_id` (`UNIQUE`) |
| `sites`, `zones`, `doors`, `cameras` | Phân cấp tòa nhà/khu vực an ninh, cấu hình cửa (relay pin, controller IP, MQTT topic, `unlock_duration`), camera RTSP |
| `access_rules` | Phân quyền truy cập cửa theo cá nhân/phòng ban, khung giờ (`start_time–end_time`), ngày trong tuần (`allowed_days`) |
| `access_logs` | Lịch sử xác thực chi tiết (`result`, `confidence`, `cosine_score`, `face_distance`, `liveness_passed`, `liveness_score`, `latency_ms`, `relay_status`, `notes`) |
| `alerts`, `alert_timelines`, `escalation_policies` | Quản lý sự cố an ninh theo SLA (`P1–P4`), gộp sự kiện trùng, leo thang L1/L2, ảnh bằng chứng (`snapshot_url`) |
| `departments`, `attendance_adjustments` | Quản lý phòng ban & điều chỉnh chấm công HR (nghỉ phép, WFH, bổ sung công) |
| `system_settings`, `notifications`, `audit_logs` | Cấu hình động, thông báo in-app và nhật ký kiểm toán toàn hệ thống |

### Cấu trúc lưu trữ Embedding v3 trong `face_profiles.face_encoding_json`

```json
{
  "version": 3,
  "algo": "sface_128d",
  "dim": 128,
  "normalized": true,
  "owner_user_id": "uuid-user",
  "owner_employee_id": "EMP-2045",
  "poses_count": 5,
  "primary": [0.0412, -0.0891, "..."],
  "poses": [[0.0412, "..."], ["..."]],
  "integrity_hash": "<HMAC-SHA256 hex digest>"
}
```

- Trước khi sử dụng bất kỳ hồ sơ nào để đối chiếu, `FaceProfile.verify_integrity()` kiểm tra số chiều, tính hữu hạn, chuẩn L2 (`0.95 ≤ ||v||₂ ≤ 1.05`), chủ sở hữu (`owner_user_id` & `owner_employee_id`) và chữ ký `integrity_hash`.

---

## 7. Các tính năng quản trị doanh nghiệp

- **Nhận diện thời gian thực (`/recognition`)**: Giám sát webcam/IP camera, khung bao động theo trạng thái (`AUTHORIZED`, `UNKNOWN`, `LOW_CONFIDENCE`, `SPOOF_DETECTED`, `INACTIVE_USER`, `ACCESS_DENIED`), điều khiển mở/khóa khẩn cấp, cảnh báo âm thanh Web Audio đa kênh.
- **Quản lý cửa & Mô phỏng cảm biến (`/doors`)**: Điều khiển khóa/mở từ xa, mô phỏng cảm biến tiếp điểm (`OPEN`, `CLOSE`, `HELD`, `FORCE`, `RESET_ALARM`), kích hoạt sơ tán (`EMERGENCY_EVACUATE`) & phong tỏa (`EMERGENCY_LOCKDOWN`).
- **Giám sát Camera RTSP (`/cameras`)**: Kiểm tra kết nối TCP/RTSP, khởi chạy luồng nhận diện nền server-side 24/7 (`rtsp_worker.py`) và Watchdog phát hiện camera mất tín hiệu.
- **Trung tâm sự cố SLA (`/alerts`)**: Tự động phân loại mức ưu tiên `P1–P4`, gộp sự kiện lặp, tự động nâng cấp `P3 → P2`, biên bản xử lý bắt buộc cho `P1/P2`, gửi cảnh báo qua WebSocket / In-App / Telegram / Webhook.
- **Báo cáo & Chấm công HR (`/reports`, `/my-attendance`)**: Phân tích lưu lượng ra vào theo Site/Zone/Cửa/Phòng ban, chấm điểm tư thế an ninh (`Security Posture Score`), bảng chấm công theo ngày/kỳ/ma trận tháng và xuất CSV an toàn chống CSV Formula Injection.

---

## 8. Cấu trúc thư mục dự án

```text
FACEGATE_AI/
├── ai-service/                        # AI Microservice (FastAPI :8001)
│   ├── app/
│   │   ├── api/                       # health.py, detection.py, embedding.py, recognition.py
│   │   ├── core/                      # config.py, image_utils.py, logging.py
│   │   └── services/
│   │       ├── face_service.py        # InsightFace ArcFace 512D + OpenCV YuNet/SFace 128D
│   │       └── liveness_service.py    # Fail-Closed Multi-Signal Passive/Temporal PAD + MiniFASNet
│   └── models/opencv_face/            # face_detection_yunet_2023mar.onnx, face_recognition_sface_2021dec.onnx
│
├── backend/                           # Backend Core API (FastAPI :8000)
│   ├── app/
│   │   ├── api/v1/                    # auth, users, faces, recognition, doors, cameras,
│   │   │                              # access_logs, access_rules, alerts, reports,
│   │   │                              # departments, dashboard, roles, sites, settings, audit, ...
│   │   ├── core/                      # config.py, security.py, utils.py, exceptions.py
│   │   ├── database/                  # session.py, init_db.py, seed.py
│   │   ├── integrations/
│   │   │   ├── ai_service_client.py   # Pooled async client tới AI Service (:8001)
│   │   │   ├── local_face_engine.py   # Fail-safe local OpenCV YuNet+SFace+PAD fallback
│   │   │   └── device_service_client.py
│   │   ├── models/                    # SQLAlchemy ORM (face.py với HMAC v3, user.py, ...)
│   │   ├── repositories/              # face_repository.py, postgres_face_repository.py
│   │   ├── services/                  # alert_engine, alert_watchdog, virtual_door_service,
│   │   │                              # rtsp_worker, hr_attendance_service, security_risk_service, ...
│   │   └── websocket/                 # manager.py (Redis Pub/Sub + local broadcast)
│   └── tests/unit/                    # Bộ kiểm thử đơn vị & bảo mật sinh trắc học (38+ test cases)
│
├── device-service/                    # Hardware Relay & Sensor Gateway (FastAPI :8002)
│   └── app/
│       ├── main.py                    # /doors/{id}/unlock, /lock, /emergency/*, /sensors/event
│       └── services/relay_driver.py   # SIMULATION / HTTP_RELAY / MQTT
│
├── frontend/                          # Web Dashboard (Next.js 16.3 + React 19 :3000)
│   ├── public/models/                 # face_landmarker.task (MediaPipe 478D)
│   ├── public/wasm/                   # MediaPipe Vision WASM runtime
│   └── src/
│       ├── app/                       # login, dashboard, recognition, face-registration,
│       │                              # users, users/enroll, doors, cameras, departments,
│       │                              # access-logs, alerts, reports, my-attendance, settings
│       ├── components/                # CreateUserFlowModal, Sidebar, TopBar, AuthGuard, ...
│       └── lib/                       # recognitionPipeline.ts, headPoseService.ts, api.ts, auth.ts, soundEngine.ts
│
├── database/                          # schema.sql, migrations/001..008, seeds/
├── infrastructure/                    # postgres init, prometheus.yml
├── scripts/                           # setup_postgres_db.py, verify_db.py, upgrade_face_profiles.py
├── docker-compose.yml                 # Docker stack
└── start_system.bat                   # Script khởi chạy nhanh 4 dịch vụ trên Windows
```

---

## 9. Hướng dẫn cài đặt & Khởi chạy

### 9.1 Yêu cầu môi trường

| Thành phần | Tối thiểu | Khuyến nghị |
| :--- | :--- | :--- |
| **Hệ điều hành** | Windows 10/11, Ubuntu 20.04+ | Windows 11 / Ubuntu 22.04 |
| **Python** | 3.10+ | 3.12 – 3.14 |
| **Node.js** | 18+ | 20 LTS |
| **PostgreSQL** | 14+ | 16 – 18 |
| **RAM / CPU** | 8 GB / 4 cores | 16 GB / 8 cores |

### 9.2 Cài đặt lần đầu (Windows PowerShell)

```powershell
# 1. Cài đặt Backend
cd backend
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
cd ..

# 2. Cài đặt AI Service
cd ai-service
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
cd ..

# 3. Cài đặt Frontend
cd frontend
npm install
cd ..
```

### 9.3 Cấu hình biến môi trường

1. Tạo `backend/.env` (tham khảo `backend/.env.example`):
   ```env
   DEBUG=True
   SECRET_KEY=thay-doi-secret-key-bao-mat
   INTERNAL_SERVICE_KEY=facegate-internal-secret-key
   DATABASE_URL=postgresql://postgres:YOUR_PASSWORD@localhost:5432/facegate_ai
   REDIS_URL=redis://localhost:6379
   AI_SERVICE_URL=http://localhost:8001
   DEVICE_SERVICE_URL=http://localhost:8002
   ALLOWED_ORIGINS=["http://localhost:3000", "http://127.0.0.1:3000"]
   ```
2. Tạo `frontend/.env.local` (tham khảo `frontend/.env.example`):
   ```env
   NEXT_PUBLIC_API_URL=http://localhost:8000
   NEXT_PUBLIC_WS_URL=ws://localhost:8000
   NEXT_PUBLIC_AI_URL=http://localhost:8001
   ```
3. Khởi tạo bảng & dữ liệu mẫu PostgreSQL:
   ```powershell
   .\backend\.venv\Scripts\python.exe backend/app/database/init_db.py
   .\backend\.venv\Scripts\python.exe backend/app/database/seed.py
   ```

### 9.4 Khởi chạy hệ thống

**Cách 1 — Chạy nhanh toàn bộ 4 dịch vụ trên Windows:**
```powershell
.\start_system.bat
```

**Cách 2 — Chạy thủ công trên 4 cửa sổ terminal:**
```powershell
# Terminal 1 — Backend API (:8000)
cd backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# Terminal 2 — AI Service (:8001)
cd ai-service
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8001 --reload

# Terminal 3 — Device Service (:8002)
cd device-service
..\backend\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8002 --reload

# Terminal 4 — Frontend (:3000)
cd frontend
npm run dev
```

### 9.5 Tài khoản đăng nhập mặc định (sau khi seed)

| Vai trò | Tài khoản (Email / Mã NV) | Mật khẩu |
| :--- | :--- | :--- |
| **Quản trị viên (ADMIN)** | `admin@facegate.ai` / `EMP-0001` | `Admin@123` |
| **An ninh (SECURITY)** | `security@facegate.ai` / `SEC-0001` | `Password@123` |
| **Nhân viên (STAFF)** | `an.nguyen@aiaccess.corp` / `EMP-2045` | `Password@123` |

---

## 10. Danh sách API Endpoints chính

### 10.1 Backend API (`http://localhost:8000`)

| Nhóm | Method | Endpoint | Mô tả |
| :--- | :---: | :--- | :--- |
| **Hệ thống** | `GET` | `/health`, `/metrics` | Kiểm tra sức khỏe & chỉ số Prometheus |
| **Xác thực** | `POST` | `/api/v1/auth/login`, `/logout` | Đăng nhập JWT (HttpOnly Cookie + Bearer), thu hồi JTI |
| **Nhân sự** | `GET/POST/PUT/DELETE` | `/api/v1/users` | CRUD nhân sự, phân quyền cửa, khóa/mở tài khoản |
| **Sinh trắc học** | `GET` | `/api/v1/faces/pre-check` | Kiểm tra điều kiện nhân viên trước khi đăng ký |
| | `POST` | `/api/v1/faces/verify-camera` | Kiểm tra độ phân giải & phần cứng camera |
| | `POST` | `/api/v1/faces/enroll` | Đăng ký/cập nhật khuôn mặt đa góc (PAD + Duplicate check + HMAC) |
| | `POST` | `/api/v1/faces/upgrade-embeddings` | Nâng cấp hồ sơ cũ sang Deep CNN L2 |
| | `DELETE` | `/api/v1/faces/{employee_id}` | Xóa hồ sơ sinh trắc học (kèm AuditLog) |
| **Nhận diện** | `POST` | `/api/v1/recognition/verify` | **Luồng xác thực 10 bước & quyết định mở cửa** |
| | `GET` | `/api/v1/recognition/logs` | Luồng nhật ký nhận diện gần nhất |
| **Cửa & Thiết bị** | `GET/POST/PUT/DELETE` | `/api/v1/doors`, `/{id}/unlock`, `/{id}/lock` | Quản lý & điều khiển đóng/mở cửa, mô phỏng cảm biến, khẩn cấp |
| **Camera** | `GET/POST` | `/api/v1/cameras`, `/{id}/test`, `/streams/*` | Quản lý camera IP/RTSP & luồng nhận diện nền |
| **Lịch sử & Cảnh báo** | `GET/PUT` | `/api/v1/access-logs`, `/api/v1/alerts` | Truy vấn/xuất CSV lịch sử, tiếp nhận & xử lý sự cố SLA |
| **Báo cáo & Quản trị** | `GET` | `/api/v1/reports/*`, `/api/v1/sites/*`, `/api/v1/settings` | Báo cáo tổng hợp, chấm công HR, rủi ro an ninh, đa địa điểm |
| **Realtime** | `WS` | `/ws/events` | Luồng sự kiện nhận diện, trạng thái cửa và cảnh báo |

### 10.2 AI Service API (`http://localhost:8001` — yêu cầu `X-Internal-Service-Key`)

| Method | Endpoint | Mô tả |
| :---: | :--- | :--- |
| `GET` | `/health` | Trạng thái mô hình (`sface_128d` / `arcface_512d`, liveness mode) |
| `POST` | `/detection/detect` | Phát hiện khuôn mặt (`bbox`, 5 `kps`, `det_score`) |
| `POST` | `/recognition/pipeline` | Pipeline đầy đủ: Detect → Quality → Passive/Temporal PAD → L2 Embedding |
| `POST` | `/embedding/extract` | Trích xuất vector embedding chuẩn hóa L2 kèm kiểm tra liveness |

### 10.3 Ví dụ Request / Response (`POST /api/v1/recognition/verify`)

**Request:**
```json
{
  "camera_id": "cam-01",
  "door_id": "door-main",
  "image_base64": "data:image/jpeg;base64,/9j/4AAQ...",
  "frames_base64": ["data:image/jpeg;base64,...", "data:image/jpeg;base64,..."],
  "multi_frame_count": 2,
  "face_count": 1
}
```

**Response (`AUTHORIZED`):**
```json
{
  "status": "AUTHORIZED",
  "result": "GRANTED",
  "confidence": 96.4,
  "similarity": 0.7842,
  "face_distance": 0.6569,
  "user_id": "uuid-user",
  "user_name": "Nguyễn Văn An",
  "employee_id": "EMP-2045",
  "department": "Khối Kỹ thuật & R&D",
  "door_id": "door-main",
  "door_name": "Cửa chính Lobby",
  "camera_id": "cam-01",
  "camera_name": "Cửa chính - Cam 01",
  "door_unlocked": true,
  "auto_lock_seconds": 5,
  "liveness_passed": true,
  "liveness_score": 0.912,
  "spoof_reasons": [],
  "quality_score": 0.96,
  "quality_issues": [],
  "message": "Xác thực thành công! Cấp quyền mở cửa Cửa chính Lobby.",
  "log_id": "uuid-log",
  "timestamp": "11:25:10"
}
```

---

## 11. Kiểm thử tự động

### Chạy toàn bộ kiểm thử Backend (38 test cases: Bảo mật sinh trắc học, PAD, RBAC, Alerts SLA, Hardware/RTSP, Governance, Reports)

```powershell
.\backend\.venv\Scripts\python.exe -m unittest `
  backend/tests/unit/test_face_access_control_security_upgrade.py `
  backend/tests/unit/test_biometric_accuracy_and_speed.py `
  backend/tests/unit/test_phase1_alerts_and_realtime.py `
  backend/tests/unit/test_phase2_alert_engine.py `
  backend/tests/unit/test_phase3_hardware_rtsp_ai.py `
  backend/tests/unit/test_phase4_enterprise_governance.py `
  backend/tests/unit/test_reports_upgrade.py `
  backend/tests/unit/test_security_auth_rbac_p0.py -v
```

### Kiểm tra kiểu TypeScript Frontend

```powershell
cd frontend
npx tsc --noEmit
```

---

## 12. Định hướng phát triển

- Tích hợp trọng số CNN chống giả mạo chuyên sâu (**MiniFASNetV2 / Silent-Face-Anti-Spoofing**) và cảm biến chiều sâu IR/3D cho các khu vực an ninh cao (`VAULT` / `HIGH_SECURITY`).
- Kích hoạt chỉ mục **pgvector HNSW** kết hợp suy luận **GPU (ONNX Runtime CUDA / TensorRT)** để mở rộng quy mô lên hàng chục nghìn nhân sự với độ trễ dưới `100ms`.
- Triển khai Edge AI node (Jetson Orin / Raspberry Pi) đồng bộ hóa danh sách embedding đã ký HMAC và hỗ trợ xác thực ngoại tuyến khi mất mạng.

---

<div align="center">

**© 2025 – 2026 FaceGate AI — Trương Văn Long (20233089)**

*Đồ án Chuyên ngành Công nghệ Phần mềm — Đại học Công nghệ Đông Á (EAUT)*

</div>
