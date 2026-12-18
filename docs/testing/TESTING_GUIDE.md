# Testing & Verification Guide

Tài liệu này mô tả bộ kiểm thử tự động (Backend Unit/Security Tests, Frontend Typecheck & Lint) và quy trình nghiệm thu trực tiếp trên camera cho **FaceGate AI**.

---

## 1. Cấu trúc bộ kiểm thử tự động Backend (`backend/tests/unit/`)

Hệ thống bao gồm **8 bộ kiểm thử `unittest` (tổng cộng 38 test case)** kiểm định toàn diện bảo mật sinh trắc học, chống giả mạo, RBAC, phần cứng, cảnh báo SLA và báo cáo, cùng 1 bộ kiểm thử chuyên biệt cho luồng đăng ký khuôn mặt (`pytest`).

| File kiểm thử | Phạm vi kiểm tra chính |
| :--- | :--- |
| [`test_face_access_control_security_upgrade.py`](../../backend/tests/unit/test_face_access_control_security_upgrade.py) | **5 bài test bảo mật sinh trắc học cốt lõi**: từ chối người lạ chưa đăng ký (`UNKNOWN`), biên cách biệt Top-1/Top-2 (`LOW_CONFIDENCE`), chặn giả mạo ảnh in/màn hình/frame đứng hình (`SPOOF_DETECTED`), từ chối tài khoản khóa (`INACTIVE_USER`), phát hiện tráo/sửa vector `HMAC-SHA256`, chống đăng ký trùng chéo tài khoản (`409 Conflict`) và ghi `AuditLog` |
| [`test_biometric_accuracy_and_speed.py`](../../backend/tests/unit/test_biometric_accuracy_and_speed.py) | Độ chính xác chuẩn hóa L2, ngưỡng Cosine/L2, đồng thuận Centroid + Pose, tốc độ khớp hồ sơ |
| [`test_security_auth_rbac_p0.py`](../../backend/tests/unit/test_security_auth_rbac_p0.py) | Đăng nhập JWT HttpOnly Cookie, phân quyền RBAC (`ADMIN`/`SECURITY`/`STAFF`/`DEVICE`), chống IDOR trên `/access-logs/my`, chống CSV Formula Injection, chống Path Traversal trên `/uploads` |
| [`test_phase1_alerts_and_realtime.py`](../../backend/tests/unit/test_phase1_alerts_and_realtime.py) | Phát hiện đa khuôn mặt (tailgating), throttle snapshot, broadcast WebSocket thời gian thực |
| [`test_phase2_alert_engine.py`](../../backend/tests/unit/test_phase2_alert_engine.py) | Deduplication cảnh báo, chính sách SLA `P1`–`P4`, tính MTTA/MTTR, leo thang sự cố tự động |
| [`test_phase3_hardware_rtsp_ai.py`](../../backend/tests/unit/test_phase3_hardware_rtsp_ai.py) | Tích hợp Device Service (`X-Internal-Service-Key`), máy trạng thái `VirtualDoorManager`, cảm biến `HELD_OPEN`/`FORCED_OPEN`, RTSP stream status |
| [`test_phase4_enterprise_governance.py`](../../backend/tests/unit/test_phase4_enterprise_governance.py) | Đa chi nhánh `Sites`/`Zones`, gói xuất Audit ký số HMAC & xác minh chữ ký, Data Retention |
| [`test_reports_upgrade.py`](../../backend/tests/unit/test_reports_upgrade.py) | Báo cáo chấm công, ma trận công, điều chỉnh công HR (`attendance_adjustments`), báo cáo rủi ro an ninh |
| [`test_face_registration.py`](../../backend/tests/unit/test_face_registration.py) | Bộ test đăng ký khuôn mặt **FRM01–FRM08** (chạy bằng `pytest`) |

---

## 2. Lệnh chạy kiểm thử (Windows PowerShell)

### 2.1 Chạy toàn bộ 8 bộ `unittest` Backend (38 test cases)
```powershell
$env:PYTHONPATH = "c:\Finish\TTNT\FACEGATE_AI\backend;c:\Finish\TTNT\FACEGATE_AI\ai-service"
.\backend\.venv\Scripts\python.exe -m unittest -v `
  backend.tests.unit.test_face_access_control_security_upgrade `
  backend.tests.unit.test_biometric_accuracy_and_speed `
  backend.tests.unit.test_phase1_alerts_and_realtime `
  backend.tests.unit.test_phase2_alert_engine `
  backend.tests.unit.test_phase3_hardware_rtsp_ai `
  backend.tests.unit.test_phase4_enterprise_governance `
  backend.tests.unit.test_reports_upgrade `
  backend.tests.unit.test_security_auth_rbac_p0
```

### 2.2 Chạy riêng bộ kiểm thử Bảo mật Sinh trắc học & Chống giả mạo
```powershell
$env:PYTHONPATH = "c:\Finish\TTNT\FACEGATE_AI\backend;c:\Finish\TTNT\FACEGATE_AI\ai-service"
.\backend\.venv\Scripts\python.exe -m unittest -v backend.tests.unit.test_face_access_control_security_upgrade
```

### 2.3 Chạy bộ test đăng ký khuôn mặt FRM01–FRM08 (khi đã cài `pytest`)
```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m pytest tests/unit/test_face_registration.py -v
```

### 2.4 Kiểm tra kiểu dữ liệu & Build Frontend (Next.js / TypeScript)
```powershell
Set-Location frontend
npx tsc --noEmit
npm run lint
npm run build
```

---

## 3. Ma trận kiểm thử bảo mật sinh trắc học (Security Acceptance Matrix)

| Kịch bản tấn công / Biên | Trạng thái kỳ vọng (`status`) | Mở cửa? | Yêu cầu bắt buộc khác |
| :--- | :--- | :---: | :--- |
| **Người thật đã đăng ký, đủ quyền & đúng khung giờ** | `AUTHORIZED` | **Có** | `cosine_score >= threshold`, `liveness_passed=True`, `multi_frame_count >= 2`, ghi `AccessLog` |
| **Người lạ chưa đăng ký đứng trước camera** | `UNKNOWN` | Không | `employee_id=None`, không gán nhầm vào tài khoản gần nhất, tạo cảnh báo `UNAUTHORIZED_ACCESS` |
| **Hai người có nét mặt tương đồng (Top-1 gần Top-2 < 0.08)** | `LOW_CONFIDENCE` | Không | Từ chối mở cửa do không đủ biên cách biệt (`margin < 0.08`) |
| **Giơ ảnh in (giấy/đen trắng/mờ) của nhân viên đã đăng ký** | `SPOOF_DETECTED` | Không | `embedding=[]`, tạo cảnh báo **P1** `BIOMETRIC_SPOOF` |
| **Giơ ảnh hoặc video hiển thị trên điện thoại / máy tính bảng** | `SPOOF_DETECTED` | Không | Bắt bởi Moiré FFT / Pixel Grid / Glare / Backlight / Bezel / Temporal PAD, tạo cảnh báo **P1** |
| **Đứng im hoàn toàn / phát khung hình đóng băng (Replay)** | `SPOOF_DETECTED` | Không | Bắt bởi `STATIC_FROZEN_FRAME_REPLAY` hoặc `LOW_TEMPORAL_LIVENESS_MOTION` |
| **Nhân viên đã đăng ký nhưng tài khoản đang bị khóa (`INACTIVE`/`LOCKED`)** | `INACTIVE_USER` | Không | Không gửi lệnh mở relay, ghi log chi tiết |
| **Nhân viên `ACTIVE` nhưng không có `AccessRule` cho cửa hiện tại** | `ACCESS_DENIED` | Không | Từ chối mở cửa, ghi log phân quyền |
| **2 người đứng cùng lúc trước camera (Tailgating)** | `ACCESS_DENIED` | Không | Lý do `MULTIPLE_FACES`, giữ cửa khóa |
| **Dữ liệu `face_encoding_json` trong DB bị sửa thủ công** | `UNKNOWN` | Không | `FaceProfile.verify_integrity()` phát hiện sai `HMAC-SHA256` và bỏ qua hồ sơ bị giả mạo |
| **Đăng ký khuôn mặt của người A vào tài khoản người B** | `HTTP 409 Conflict` | — | Chặn hoàn toàn trùng lặp sinh trắc học chéo tài khoản |

---

## 4. Quy trình nghiệm thu trực tiếp trên Camera (Manual Live Checklist)

Trước mỗi đợt bàn giao hoặc sau khi điều chỉnh ngưỡng AI:

1. **Đăng ký mới 5 góc mặt (`/face-registration`)**:
   - Chọn nhân viên chưa có hồ sơ -> hoàn thành đủ 5 góc (Chính diện, Trái, Phải, Ngước, Cúi).
   - Xác nhận hệ thống trả về thành công, không có lỗi console React/API, và hiển thị hồ sơ mới trong danh sách.
2. **Kiểm tra chống trùng lặp**:
   - Dùng chính người vừa đăng ký thử đăng ký vào một tài khoản nhân viên khác -> xác nhận hệ thống báo lỗi trùng khuôn mặt (`409 Conflict`).
3. **Nhận diện chính chủ (`/recognition`)**:
   - Đứng trước camera ở khoảng cách 40–80 cm, đủ sáng -> xác nhận trạng thái **`AUTHORIZED`**, hiển thị đúng tên & `employee_id`, cửa ảo chuyển sang `UNLOCKED` rồi tự động khóa lại sau `unlock_duration` giây.
4. **Kiểm tra người lạ chưa đăng ký**:
   - Mời người thứ hai (chưa đăng ký) đứng trước camera -> xác nhận hiển thị **`UNKNOWN`**, **tuyệt đối không** hiện tên người thứ nhất và không mở cửa.
5. **Kiểm tra chống giả mạo (PAD)**:
   - Dùng điện thoại mở ảnh rõ nét của người đã đăng ký đưa trước camera -> xác nhận hệ thống báo **`SPOOF_DETECTED`**, cửa giữ `LOCKED` và phát sinh cảnh báo **P1** tại `/alerts`.
6. **Kiểm tra khóa tài khoản**:
   - Vào `/users` chuyển trạng thái nhân viên sang `INACTIVE` -> đưa người đó ra trước camera -> xác nhận trả về **`INACTIVE_USER`** và không mở cửa.
