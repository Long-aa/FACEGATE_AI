# Database Schema & Data Governance Guide

Tài liệu này mô tả cấu trúc cơ sở dữ liệu PostgreSQL (`facegate_ai`, PostgreSQL 16/18) của hệ thống **FaceGate AI**, bao gồm sơ đồ quan hệ thực thể (ERD), 18 bảng dữ liệu chính, cấu trúc lưu trữ sinh trắc học bảo mật `face_profiles`, hệ thống migrations và chính sách lưu giữ dữ liệu.

- Master Schema: [`database/schema.sql`](../../database/schema.sql)
- Migrations: [`database/migrations/`](../../database/migrations/) (`001` – `008`)
- Khởi tạo & Seed: [`backend/app/db/init_db.py`](../../backend/app/db/init_db.py), [`backend/app/db/seed.py`](../../backend/app/db/seed.py)

---

## 1. Sơ đồ quan hệ thực thể cốt lõi (Core ERD)

```mermaid
erDiagram
    SITES ||--o{ ZONES : "contains"
    ZONES ||--o{ DOORS : "secures"
    DOORS ||--o{ CAMERAS : "monitored_by"
    DOORS ||--o{ ACCESS_RULES : "governed_by"
    USERS ||--o{ ACCESS_RULES : "granted"
    USERS ||--o| FACE_PROFILES : "owns_unique"
    USERS ||--o{ USER_ROLES : "assigned"
    ROLES ||--o{ USER_ROLES : "defines"
    USERS ||--o{ ACCESS_LOGS : "generates"
    DOORS ||--o{ ACCESS_LOGS : "records"
    CAMERAS ||--o{ ACCESS_LOGS : "captures"
    ACCESS_LOGS ||--o{ ALERTS : "triggers"
    ALERTS ||--o{ ALERT_TIMELINES : "tracks"
    USERS ||--o{ NOTIFICATIONS : "receives"

    USERS {
        varchar id PK
        varchar employee_id UK
        varchar full_name
        varchar email UK
        varchar department
        varchar role
        varchar status
        boolean is_deleted
    }

    FACE_PROFILES {
        varchar id PK
        varchar user_id FK
        varchar employee_id UK
        jsonb face_encoding_json
        float quality_score
        int samples_count
        varchar status
    }

    SITES {
        varchar id PK
        varchar code UK
        varchar name
        varchar timezone
    }

    ZONES {
        varchar id PK
        varchar site_id FK
        varchar code UK
        varchar security_level
    }

    DOORS {
        varchar id PK
        varchar door_code UK
        varchar zone_id FK
        varchar status
        varchar lock_status
        int unlock_duration
    }

    ACCESS_LOGS {
        varchar id PK
        bigint log_number
        timestamptz timestamp
        varchar user_id FK
        varchar door_id FK
        varchar result
        float cosine_score
        float face_distance
        boolean liveness_passed
        float liveness_score
    }

    ALERTS {
        varchar id PK
        varchar alert_type
        varchar priority
        varchar severity
        varchar status
        int occurrence_count
        int mtta_seconds
        int mttr_seconds
    }
```

---

## 2. Danh mục 18 bảng dữ liệu PostgreSQL

Tất cả khóa chính `id` đều dùng `VARCHAR(36)` sinh tự động từ `gen_random_uuid()::text` (extension `pgcrypto`).

### 2.1 Nhóm Nhân sự, Phân quyền & Sinh trắc học
| Bảng | Mô tả | Cột & Ràng buộc quan trọng |
| :--- | :--- | :--- |
| **`roles`** | Vai trò hệ thống (`ADMIN`, `SECURITY`, `STAFF`, `DEVICE`) | `code` (UNIQUE), `permissions` (`JSONB` danh sách quyền chi tiết) |
| **`users`** | Hồ sơ nhân viên & tài khoản đăng nhập | `employee_id` (UNIQUE), `email` (UNIQUE), `department`, `role`, `status` (`ACTIVE`/`INACTIVE`/`LOCKED`), `hashed_password` (bcrypt), `is_deleted` (Soft Delete) |
| **`user_roles`** | Bảng trung gian nhiều–nhiều giữa `users` và `roles` | PK phức hợp `(user_id, role_id)`, `ON DELETE CASCADE` |
| **`departments`** | Phòng ban & chính sách cửa mặc định theo phòng ban | `code` (UNIQUE), `name` (UNIQUE), `access_level`, `allowed_doors` (`JSONB`), `status` |
| **`face_profiles`** | Hồ sơ vector sinh trắc học độc lập cho từng nhân viên | `user_id` (**UNIQUE FK** -> `users.id` `ON DELETE CASCADE`), `employee_id` (**UNIQUE**), `face_encoding_json` (`JSONB` v3 có `HMAC-SHA256`), `encoding`/`embedding` (`DOUBLE PRECISION[]`), `quality_score`, `samples_count`, `master_photo_url`, `status` |

### 2.2 Nhóm Hạ tầng Đa chi nhánh, Cửa & Camera
| Bảng | Mô tả | Cột & Ràng buộc quan trọng |
| :--- | :--- | :--- |
| **`sites`** | Tòa nhà / Chi nhánh doanh nghiệp | `code` (UNIQUE), `name`, `address`, `timezone` (`Asia/Ho_Chi_Minh`), `status`, `is_deleted` |
| **`zones`** | Khu vực phân cấp an ninh thuộc `sites` | `site_id` (FK -> `sites.id`), `code` (UNIQUE), `security_level` (`STANDARD`/`RESTRICTED`/`CRITICAL`), `floor_label`, `is_deleted` |
| **`doors`** | Thiết bị cửa, thông số relay và trạng thái khóa | `door_code` (UNIQUE), `zone_id` (FK -> `zones.id`), `status` (`Online`/`Offline`), `lock_status` (`Locked`/`Unlocked`), `relay_pin`, `controller_ip`, `mqtt_topic`, `unlock_duration` (mặc định `5` giây), `is_deleted` |
| **`cameras`** | Camera RTSP/Webcam gắn với cửa | `camera_code` (UNIQUE), `door_id` (FK -> `doors.id`), `rtsp_url`, `ip_address`, `port` (`554`), `fps`, `resolution`, `status`, `is_deleted` |

### 2.3 Nhóm Kiểm soát ra vào, Sự cố & SLA
| Bảng | Mô tả | Cột & Ràng buộc quan trọng |
| :--- | :--- | :--- |
| **`access_rules`** | Luật phân quyền mở cửa theo nhân viên hoặc phòng ban và lịch giờ | `door_id` (FK -> `doors.id`), `user_id` (FK -> `users.id`, nullable), `department` (nullable), `start_time`, `end_time`, `allowed_days` (`JSONB` `[1..7]`), `is_active` |
| **`access_logs`** | Nhật ký mọi lượt xác thực khuôn mặt & trạng thái relay | `log_number` (Sequence `access_log_number_seq` từ `1000`), `timestamp`, `user_id`, `employee_id`, `door_id`, `camera_id`, `result` (6 trạng thái chuẩn), `confidence`, `cosine_score`, `face_distance`, `liveness_passed`, `liveness_score`, `latency_ms`, `ai_model`, `live_photo_url`, `relay_status`, `notes` |
| **`alerts`** | Trung tâm cảnh báo an ninh & sự cố theo SLA | `alert_type`, `severity`, `priority` (`P1`–`P4`), `category`, `status` (`UNRESOLVED`/`ACKNOWLEDGED`/`RESOLVED`), `occurrence_count`, `last_seen_at`, `assigned_to_id`, `ack_due_at`, `resolve_due_at`, `escalation_level`, `resolution_code`, `mtta_seconds`, `mttr_seconds` |
| **`alert_timelines`** | Nhật ký vết xử lý từng bước của một cảnh báo | `alert_id` (FK -> `alerts.id` `ON DELETE CASCADE`), `event_type`, `actor_id`, `actor_name`, `message`, `metadata` (`JSONB`) |
| **`escalation_policies`** | Chính sách SLA & quy trình leo thang cho từng mức `P1`–`P4` | `priority` (UNIQUE), `ack_sla_seconds`, `resolve_sla_seconds`, `escalate_l1_role`, `escalate_l2_role`, `channels` (`JSONB`), `playbook_steps` (`JSONB`) |

### 2.4 Nhóm Hệ thống, Kiểm toán & Chấm công
| Bảng | Mô tả | Cột & Ràng buộc quan trọng |
| :--- | :--- | :--- |
| **`system_settings`** | Cấu hình động dạng Key–Value JSONB (ngưỡng AI, chấm công, lưu trữ) | `key` (UNIQUE), `value` (`JSONB`), `category` |
| **`notifications`** | Thông báo nội bộ cho người vận hành | `user_id` (FK -> `users.id` `ON DELETE CASCADE`), `title`, `message`, `type`, `is_read` |
| **`audit_logs`** | Nhật ký kiểm toán hành động nhạy cảm (đăng nhập, đăng ký/xóa mặt, đổi quyền, điều khiển cửa) | `action`, `user_id`, `user_name`, `entity_type`, `entity_id`, `details` (`JSONB`), `ip_address`, `created_at` |
| **`attendance_adjustments`** | Điều chỉnh công HR (nghỉ phép, WFH, quên chấm công) | `UNIQUE (employee_id, work_date)`, `adjustment_type`, `work_credit_override`, `custom_check_in`, `custom_check_out`, `approved_by` |

---

## 3. Bảo vệ dữ liệu sinh trắc học trong `face_profiles`

1. **Ràng buộc 1–1 tuyệt đối (`UNIQUE user_id` & `UNIQUE employee_id`)**:
   - Một tài khoản chỉ sở hữu duy nhất một `FaceProfile` đang hoạt động.
   - Khi đăng ký lại (Re-enroll), hồ sơ cũ của đúng `user_id` được thay thế nguyên tử; không bao giờ ghi đè hoặc trộn lẫn sang tài khoản khác.
   - Khi xóa nhân viên, khóa ngoại `ON DELETE CASCADE` tự động xóa dữ liệu sinh trắc học đi kèm.
2. **Định dạng lưu trữ v3 có niêm phong toàn vẹn (`face_encoding_json`)**:
   - Chứa `version: 3`, `model` (`sface_128d` hoặc `arcface_512d`), `dimension`, `owner_user_id`, `owner_employee_id`, vector tâm `centroid` (chuẩn hóa L2), tập góc `poses` và chữ ký **`integrity_hash` (`HMAC-SHA256`)**.
   - Nếu dữ liệu JSONB trong DB bị chỉnh sửa trái phép hoặc tráo `owner_user_id`, hàm `FaceProfile.verify_integrity()` lập tức phát hiện và loại bỏ hồ sơ khỏi quá trình so khớp.
3. **Không lưu vector yếu**:
   - Hồ sơ legacy dùng vector hình học `geom_v2_128d` không được phép đối chiếu khi xác thực ảnh Deep CNN và được đánh dấu nâng cấp qua `POST /api/v1/faces/upgrade-embeddings` hoặc yêu cầu đăng ký lại.

---

## 4. Chỉ mục hiệu năng (Composite Performance Indexes)

Để đảm bảo truy vấn Dashboard, Báo cáo chấm công và Kiểm soát ra vào nhanh ở quy mô lớn:

- `idx_access_logs_ts_res` trên `access_logs(timestamp DESC, result)` — lọc nhật ký theo thời gian & kết quả.
- `idx_access_logs_emp_ts` trên `access_logs(employee_id, timestamp DESC)` — tính công theo nhân viên.
- `idx_access_logs_door_ts` trên `access_logs(door_id, timestamp DESC)` — thống kê lưu lượng theo cửa.
- `idx_access_rules_door_active` trên `access_rules(door_id, is_active)` — kiểm tra quyền mở cửa tức thì trong luồng nhận diện.
- `idx_alerts_priority_status` trên `alerts(priority, status, timestamp DESC)` — hàng đợi sự cố SLA.
- `idx_alert_timelines_alert_created` trên `alert_timelines(alert_id, created_at ASC)` — dòng thời gian sự cố.
- `idx_notifications_user_unread` trên `notifications(user_id, is_read, created_at DESC)` — đếm thông báo chưa đọc.

---

## 5. Lịch sử Migrations (`database/migrations/`)

| File Migration | Nội dung thay đổi |
| :--- | :--- |
| `001_init_schema.sql` | Khởi tạo các bảng cốt lõi (`roles`, `users`, `face_profiles`, `doors`, `cameras`, `access_rules`, `access_logs`, `alerts`, `system_settings`, `notifications`, `audit_logs`) |
| `002_access_logs_matrix.sql` | Bổ sung các trường ma trận nhận diện (`cosine_score`, `face_distance`, `liveness_passed`, `liveness_score`, `latency_ms`, `relay_status`) |
| `003_pgvector_upgrade.sql` | Nâng cấp hỗ trợ `pgvector` và chỉ mục tìm kiếm vector |
| `004_avatar_url_text.sql` | Mở rộng kiểu dữ liệu `avatar_url` thành `TEXT` |
| `005_departments_and_indexes.sql` | Thêm bảng `departments` và bộ chỉ mục hiệu năng phức hợp |
| `006_alert_incident_sla_upgrade.sql` | Bổ sung `alert_timelines`, `escalation_policies` và cột SLA (`priority`, `ack_due_at`, `resolve_due_at`, `mtta_seconds`, `mttr_seconds`) |
| `007_enterprise_sites_zones_governance.sql` | Bổ sung mô hình đa chi nhánh `sites`, `zones` và liên kết `doors.zone_id` |
| `008_attendance_adjustments.sql` | Bổ sung bảng điều chỉnh chấm công HR `attendance_adjustments` |

---

## 6. Chính sách Soft Delete & Lưu giữ dữ liệu (Data Retention)

- **Soft Delete**: Các thực thể vận hành (`users`, `doors`, `cameras`, `sites`, `zones`) sử dụng cờ `is_deleted = TRUE` để không làm mất lịch sử liên kết trên `access_logs` và `audit_logs`.
- **Snapshot & Log Retention**: Quản trị viên theo dõi dung lượng tại `GET /api/v1/system-logs/retention/stats` và kích hoạt dọn dẹp theo chính sách qua `POST /api/v1/system-logs/retention/run` (xóa ảnh chụp quá hạn trong `backend/uploads/snapshots/` theo cấu hình `system_settings`).
