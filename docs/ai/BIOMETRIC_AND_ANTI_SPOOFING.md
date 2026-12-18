# Face Recognition & Anti-Spoofing (Biometric Zero-Trust Guide)

Tài liệu này mô tả chi tiết kiến trúc thuật toán nhận diện khuôn mặt, quy trình chống giả mạo (**Presentation Attack Detection — PAD**), quy trình đăng ký 5 góc mặt và cơ chế bảo vệ tính toàn vẹn dữ liệu sinh trắc học của hệ thống **FaceGate AI**.

> **Nguyên tắc bảo mật cốt lõi (Zero-Trust Fail-Closed):**
> - Không bao giờ mặc định gán khuôn mặt đầu vào cho tài khoản có độ tương đồng cao nhất (*Nearest-Neighbor*).
> - **Anti-Spoofing (PAD) luôn chạy trước Identity Matching**. Nếu phát hiện giả mạo hoặc không thể xác minh liveness, hệ thống từ chối truy cập ngay lập tức (`SPOOF_DETECTED`) và không trích xuất vector định danh.
> - Chỉ kích hoạt lệnh mở cửa (Relay / Virtual Door) khi danh tính được xác thực chính xác, đạt đồng thời ngưỡng Cosine, khoảng cách L2, biên cách biệt Top-1/Top-2, vượt qua PAD, tài khoản đang `ACTIVE` và có quyền mở đúng cửa đó (`status == "AUTHORIZED"`).

---

## 1. Luồng xử lý nhận diện 10 bước (10-Step Zero-Trust Pipeline)

```mermaid
flowchart TD
    S1["1. Camera Frame Capture (Sequential frames_base64, <=640px unmirrored JPEG)"] --> S2["2. Face Detection (YuNet / SCRFD)"]
    S2 -->|"face_count == 0"| R_UNK["UNKNOWN"]
    S2 -->|"face_count > 1"| R_MF["ACCESS_DENIED (MULTIPLE_FACES)"]
    S2 -->|"face_count == 1"| S3["3. Quality Gate & 5-Point Alignment (Size, Luma, Blur, Yaw/Roll)"]
    S3 -->|"Quality < 0.45"| R_LC1["LOW_CONFIDENCE (QUALITY_LOW)"]
    S3 -->|"Pass"| S4["4. Fail-Closed Anti-Spoofing / PAD (Passive + Temporal + MiniFASNet)"]
    S4 -->|"Spoof / Unverified"| R_SPF["SPOOF_DETECTED + P1 BIOMETRIC_SPOOF Alert"]
    S4 -->|"Live (is_live == True)"| S5["5. Deep CNN L2-Normalized Embedding Extraction (ArcFace 512D / SFace 128D)"]
    S5 --> S6["6. FaceProfile Integrity Verification (HMAC-SHA256 + L2 Norm + Vector Space Isolation)"]
    S6 --> S7["7. Anti-FAR Matching (Centroid+Pose Consensus + Cosine Threshold + L2 Distance + Top1-Top2 Margin)"]
    S7 -->|"score < low_conf_floor"| R_UNK2["UNKNOWN"]
    S7 -->|"low_conf_floor <= score < threshold OR margin < 0.08"| R_LC2["LOW_CONFIDENCE"]
    S7 -->|"Matched & High Margin"| S8["8. Ownership, Account Status & RBAC/Schedule Check"]
    S8 -->|"User != ACTIVE"| R_INA["INACTIVE_USER"]
    S8 -->|"Multi-frame < 2"| R_LC3["LOW_CONFIDENCE (MULTI_FRAME_PENDING)"]
    S8 -->|"No Door/Schedule Permission"| R_DEN["ACCESS_DENIED"]
    S8 -->|"All Checks Passed"| S9["9. Status = AUTHORIZED -> Unlock Virtual Door & Physical Relay"]
    S9 --> S10["10. Audit AccessLog + Real-time WebSocket Broadcast (Never log raw vectors)"]
```

---

## 2. 6 trạng thái xác thực chuẩn (Canonical Access Statuses)

Mọi phản hồi từ `POST /api/v1/recognition/verify` và mọi bản ghi `access_logs` đều chuẩn hóa về đúng 6 trạng thái:

| Trạng thái (`status`) | Mở cửa? | Điều kiện kích hoạt | Hành động hệ thống |
| :--- | :---: | :--- | :--- |
| **`AUTHORIZED`** | **Có** | Đạt tất cả 10 bước kiểm tra: 1 khuôn mặt hợp lệ, PAD đạt, khớp Deep CNN vượt ngưỡng Cosine/L2/Margin, `multi_frame_count >= 2`, user `ACTIVE`, có quyền mở cửa hiện tại | Kích hoạt mở cửa (`VirtualDoorManager` + Device Relay), ghi `AccessLog`, phát sự kiện `RECOGNITION_EVENT` |
| **`UNKNOWN`** | Không | Không có khuôn mặt (`face_count == 0`), hoặc độ tương đồng nằm dưới sàn `low_conf_floor` (người lạ chưa đăng ký), hoặc chưa có FaceProfile hợp lệ nào cùng không gian vector | Giữ cửa khóa, ghi log (`employee_id=None`), tạo cảnh báo `UNAUTHORIZED_ACCESS` (có throttle) |
| **`LOW_CONFIDENCE`** | Không | Khuôn mặt nằm trong vùng mơ hồ (`low_conf_floor <= score < threshold`), hoặc biên cách biệt giữa người Top-1 và Top-2 nhỏ hơn `min_margin (0.08)`, hoặc chất lượng ảnh `< 0.45`, hoặc chưa đủ `2` frame liên tiếp | Giữ cửa khóa, không tiết lộ/gán nhầm danh tính, yêu cầu người dùng căn lại góc mặt |
| **`SPOOF_DETECTED`** | Không | Vi phạm bất kỳ bộ kiểm tra Passive PAD, Temporal PAD, MiniFASNet ONNX hoặc Client EAR/Micro-motion freeze | Giữ cửa khóa ngay lập tức, trả `embedding=[]`, tạo cảnh báo mức **P1** (`BIOMETRIC_SPOOF`) |
| **`INACTIVE_USER`** | Không | Nhận diện khớp người đã đăng ký nhưng `users.status != 'ACTIVE'` (tài khoản bị khóa, đình chỉ hoặc vô hiệu hóa) | Giữ cửa khóa, từ chối mở relay, ghi log chi tiết |
| **`ACCESS_DENIED`** | Không | Nhận diện khớp nhân viên `ACTIVE` nhưng không có quyền mở cửa tại khu vực/khung giờ này (`access_rules`), hoặc phát hiện nhiều khuôn mặt cùng lúc (`MULTIPLE_FACES` — chống tailgating) | Giữ cửa khóa, ghi log và cảnh báo an ninh tương ứng |

---

## 3. Kiến trúc mô hình nhận diện (Dual Deep CNN Engines)

Hệ thống hỗ trợ 2 kiến trúc Deep CNN với **Vector Space Isolation** (tuyệt đối không so sánh chéo vector giữa các mô hình khác nhau):

| Thuộc tính | Primary Engine (Khuyến nghị Production) | Secondary Engine (Mặc định sẵn dùng) | Local Fail-Safe Fallback |
| :--- | :--- | :--- | :--- |
| **Tên mô hình (`model_name`)** | `arcface_512d` | `sface_128d` | `sface_128d` |
| **Detector** | InsightFace SCRFD (`buffalo_l`) | OpenCV YuNet (`face_detection_yunet_2023mar.onnx`) | OpenCV YuNet (chạy trong Backend khi `:8001` offline) |
| **Recognizer** | InsightFace ArcFace ResNet (`w600k_r50`) | OpenCV SFace (`face_recognition_sface_2021dec.onnx`) | OpenCV SFace |
| **Số chiều vector** | `512` (`float32`, L2-normalized) | `128` (`float32`, L2-normalized) | `128` (`float32`, L2-normalized) |
| **Ngưỡng Cosine hợp lệ** | `[0.55, 0.72]` (mặc định `0.55`) | `[0.50, 0.68]` (mặc định `0.51` ở cài đặt `0.60`) | `[0.50, 0.68]` |
| **Sàn `low_conf_floor`** | `max(0.40, threshold - 0.12)` | `max(0.36, threshold - 0.12)` | `max(0.36, threshold - 0.12)` |
| **Biên cách biệt `min_margin`** | `0.08` | `0.08` | `0.08` |

> **Quy tắc chống hạ cấp (No Weak Fallback):**
> Khi request có gửi ảnh `image_base64`, Backend **tuyệt đối không** rơi về vector hình học landmark từ trình duyệt (`geom_v2_128d`). Nếu cả AI Service (`:8001`) lẫn Local Fail-Safe Engine không sẵn sàng, hệ thống **fail-closed** (trả từ chối truy cập thay vì so sánh bằng vector yếu).

---

## 4. Toán học chuẩn hóa & Thuật toán chống nhận nhầm (Anti-FAR)

### 4.1 Chuẩn hóa L2 (L2 Normalization)
Mọi vector đặc trưng $v \in \mathbb{R}^d$ trước khi lưu vào cơ sở dữ liệu và trước khi so sánh đều được chuẩn hóa đơn vị:

$$\hat{v} = \frac{v}{\|v\|_2}, \quad \|\hat{v}\|_2 = \sqrt{\sum_{i=1}^{d} v_i^2} = 1.0$$

Khi cả hai vector $\hat{a}, \hat{b}$ đã chuẩn hóa L2:
- **Cosine Similarity**: $s(\hat{a}, \hat{b}) = \hat{a} \cdot \hat{b} \in [-1, 1]$
- **Euclidean (L2) Distance**: $d_{L2}(\hat{a}, \hat{b}) = \|\hat{a} - \hat{b}\|_2 = \sqrt{2(1 - s(\hat{a}, \hat{b}))}$

Ngưỡng khoảng cách tối đa cho phép được ràng buộc đồng thời với ngưỡng Cosine $\tau$:

$$d_{L2} \le \sqrt{2(1 - \tau)}$$

### 4.2 Điểm đồng thuận Centroid & Pose (Anti-FAR Consensus)
Mỗi người dùng được lưu trữ 1 vector tâm (**Centroid**) cùng tối đa 5 vector góc mặt (**Poses**: Straight, Left, Right, Up, Down). Để ngăn chặn một pose đơn lẻ nhiễu gây khớp nhầm với người lạ:

1. Tính `centroid_score` = Cosine giữa ảnh đầu vào và Centroid của tài khoản.
2. Tính `best_pose_score` = Cosine lớn nhất trên các pose hợp lệ của tài khoản.
3. Nếu tài khoản có pose và `centroid_score >= threshold - 0.08`:
   $$\text{effective\_score} = 0.55 \times \text{centroid\_score} + 0.45 \times \text{best\_pose\_score}$$
4. Ngược lại (centroid quá xa), giữ nguyên `effective_score = centroid_score` (không cho phép 1 pose lạc loài kéo điểm vượt ngưỡng).

### 4.3 Kiểm tra biên cách biệt Top-1 / Top-2 (Disambiguation Margin)
Khi hệ thống có từ 2 nhân viên trở lên cùng không gian vector, người đứng đầu (`top1_score`) bắt buộc phải bỏ xa người đứng thứ hai (`top2_score`):

$$\text{margin} = \text{top1\_score} - \text{top2\_score} \ge 0.08$$

Nếu $\text{margin} < 0.08$, hệ thống kết luận khuôn mặt không đủ rõ để phân biệt giữa hai tài khoản tương đồng và trả về `LOW_CONFIDENCE` (không mở cửa).

---

## 5. Kiểm tra chất lượng ảnh & Căn chỉnh khuôn mặt (Face Quality & Alignment)

Trước khi đưa vào mô hình trích xuất đặc trưng, AI Service thực hiện căn chỉnh 5 điểm mốc mắt–mũi–miệng (`alignCrop`) và kiểm định 5 tiêu chí chất lượng (`check_face_quality`):

| Tiêu chí | Ngưỡng bắt buộc | Lý do kỹ thuật |
| :--- | :--- | :--- |
| **Kích thước khuôn mặt** | `>= 64 px` (chiều rộng & cao ROI) | Tránh nhận diện khuôn mặt quá nhỏ ở xa gây sai lệch embedding |
| **Độ sáng trung bình (Luma)** | `[40, 230]` (trên thang 0–255) | Loại bỏ ảnh ngược sáng đen kịt hoặc cháy sáng mất nét |
| **Độ sắc nét (Laplacian Variance)** | `>= 22.0` | Loại bỏ ảnh nhòe do chuyển động nhanh hoặc mất nét camera |
| **Góc xoay ngang (Yaw Asymmetry)** | `<= 0.58` (từ tỉ lệ khoảng cách 2 mắt–mũi) | Đảm bảo khuôn mặt không quay nghiêng quá mức khi xác thực |
| **Góc nghiêng đầu (Roll Angle)** | `<= 22°` | Giữ hình học khuôn mặt ổn định trước khi `alignCrop` |
| **Tổng điểm chất lượng (`quality_score`)** | `>= 0.45` | Cổng tổng hợp đầu vào cho cả đăng ký và xác thực |

---

## 6. Hệ thống Chống giả mạo đa tầng (Multi-Signal Fail-Closed Anti-Spoofing / PAD)

Hệ thống kết hợp **3 lớp PAD** ở Server và **1 lớp Liveness** ở Client:

### 6.1 Passive PAD (Phân tích vật lý & tần số khung hình đơn — `ai-service/app/services/liveness_service.py`)

| Tín hiệu tấn công (`reason`) | Dạng giả mạo bị chặn | Điều kiện phát hiện cốt lõi |
| :--- | :--- | :--- |
| `BLURRY_OR_LOW_RES_PRINT` | Ảnh in độ phân giải thấp, ảnh chụp mờ | Phương sai Laplacian thô `lap_raw < 15.0` |
| `FLAT_PAPER_TEXTURE` | Ảnh in giấy phẳng thiếu kết cấu da thật | Difference-of-Gaussians `dog_std < 1.6` đồng thời `lap_raw < 22.0` |
| `GRAYSCALE_OR_WASHED_PRINT` | Ảnh in đen trắng hoặc ảnh in bạc màu | Độ bão hòa HSV thấp bất thường & độ lệch chuẩn kênh màu YCrCb (`Cr`, `Cb`) phẳng |
| `MOIRE_SCREEN_PATTERN` | Ảnh/video phát trên điện thoại, máy tính bảng, laptop | Phổ tần số 2D FFT phát hiện đỉnh sọc Moiré cao (`fft_peak_ratio > 24.0`) |
| `SCREEN_PIXEL_GRID` | Lưới điểm ảnh RGB của màn hình hiển thị cận cảnh | `pixel_grid_ratio > 5.0` kết hợp `lap_raw > 85.0` và `fft_peak > 14.0` |
| `SPECULAR_SCREEN_GLARE` | Mặt kính màn hình điện thoại / ảnh ép plastic phản quang | Tỷ lệ vùng chói gương bão hòa thấp `glare_ratio > 0.14` |
| `SCREEN_BACKLIGHT_CAST` | Ánh sáng xanh (backlight) đặc trưng của màn hình LCD/OLED | Chênh lệch kênh màu `B - R > 42` trong vùng sáng `V > 140` |
| `DEVICE_OR_PHOTO_BEZEL` | Khung viền điện thoại, máy tính bảng hoặc cạnh giấy ảnh bao quanh mặt | Canny Edge + Hough Line Transform phát hiện `>= 3` cạnh thẳng bao quanh ROI mặt |

### 6.2 Temporal PAD (Phân tích chuỗi khung hình liên tiếp — `frames_base64`)
Khi Client gửi kèm chuỗi 2–3 khung hình liên tiếp cách nhau vài trăm mili-giây:

- **`STATIC_FROZEN_FRAME_REPLAY`**: `max_diff < 0.45` — phát hiện ảnh tĩnh gắn cố định trên giá đỡ hoặc video bị đứng hình.
- **`LOW_TEMPORAL_LIVENESS_MOTION`**: `mean_diff < 0.85` đồng thời `max_diff < 1.05` — phát hiện ảnh chụp/màn hình thiếu vi chuyển động sinh học tự nhiên của người thật.

### 6.3 Deep CNN Anti-Spoofing (Tùy chọn MiniFASNetV2 ONNX)
Khi cấu hình đặt file model `minifasnet_v2.onnx` (hoặc tương đương) vào thư mục `ai-service/models/`:
- Chạy suy luận softmax trên ROI khuôn mặt để lấy xác suất mặt thật $p_{\text{cnn}}$.
- Hợp nhất với điểm Passive/Temporal PAD:
  $$p_{\text{final}} = 0.70 \times p_{\text{cnn}} + 0.30 \times p_{\text{pad}}$$
- Yêu cầu đạt ngưỡng $p_{\text{final}} \ge 0.65$ mới kết luận `is_live = True`.

### 6.4 Client-Side Active/Passive Liveness (`frontend/src/lib/recognitionPipeline.ts`)
- Theo dõi **Eye Aspect Ratio (EAR)** để nhận biết chớp mắt tự nhiên.
- Đo vi chuyển động landmark 478D giữa các frame liên tiếp để phát hiện ảnh tĩnh (freeze) ngay trên trình duyệt trước khi mở khóa luồng xác thực.

> **Chế độ Fail-Closed:** Nếu mô hình PAD chưa được nạp, ảnh ROI rỗng hoặc phát sinh ngoại lệ trong quá trình kiểm tra, `LivenessService` luôn trả về `(is_live=False, score=0.0)` — tuyệt đối không bỏ qua bước kiểm tra giả mạo.

---

## 7. Quy trình Đăng ký Khuôn mặt 5 góc & Chống trùng lặp (`backend/app/api/v1/faces.py`)

1. **Tiền kiểm tra (`POST /api/v1/faces/pre-check` & `/verify-camera`)**: Kiểm tra kết nối camera, độ sáng, 1 khuôn mặt duy nhất trong khung hình.
2. **Thu nhận 5 góc mặt chuẩn hóa (Unmirrored)**:
   - Giao diện hướng dẫn MediaPipe Head Pose thu thập 5 góc: **Chính diện (`0°`)**, **Trái (`-15°`)**, **Phải (`+15°`)**, **Ngước (`+10°`)**, **Cúi (`-10°`)**.
   - Ảnh gửi lên server luôn ở tọa độ thật (không lật gương `unmirrored`).
   - Tuyệt đối không có cơ chế tự sinh vector băm giả lập nếu không tách được khuôn mặt.
3. **Kiểm định Server-side (`POST /api/v1/faces/enroll`)**:
   - Đảm bảo `face_count == 1` trên từng ảnh.
   - Bắt buộc chạy `check_liveness=True` trên ảnh chính diện để chặn đăng ký bằng ảnh chụp/điện thoại.
   - Đạt ngưỡng chất lượng `quality_score >= 0.45`.
   - **Intra-Session Consistency**: Các ảnh góc mặt trong cùng một phiên đăng ký phải thuộc cùng một người (`>= 0.40` với SFace, `>= 0.45` với ArcFace) — ngăn chặn việc trộn mặt của 2 người khác nhau vào cùng 1 hồ sơ.
   - **Cross-Account Duplicate Prevention**: Đối chiếu Centroid và từng Pose mới với toàn bộ `face_profiles` đang hoạt động của các tài khoản khác. Nếu vượt ngưỡng trùng lặp (`>= 0.48` với SFace, `>= 0.58` với ArcFace), hệ thống từ chối ngay với **`HTTP 409 Conflict`** — loại bỏ hoàn toàn nguy cơ 2 tài khoản dùng chung dữ liệu khuôn mặt.
4. **Tính Centroid & Niêm phong toàn vẹn**:
   - Tính trung bình các pose hợp lệ rồi chuẩn hóa L2 để tạo Centroid.
   - Gắn cứng `owner_user_id` và `owner_employee_id`, ký `HMAC-SHA256` bằng `SECRET_KEY`.
   - Ghi nhận dấu vết vào `audit_logs` (`FACE_ENROLL`, `FACE_DELETE`).

---

## 8. Bảo mật & Tính toàn vẹn dữ liệu sinh trắc học (`FaceProfile` v3)

Mỗi bản ghi trong bảng `face_profiles` lưu payload JSONB cấu trúc v3:

```json
{
  "version": 3,
  "model": "sface_128d",
  "dimension": 128,
  "owner_user_id": 2,
  "owner_employee_id": "EMP-001",
  "centroid": [0.0412, -0.0983, "... (128 floats, L2 norm = 1.0)"],
  "poses": {
    "straight": ["..."],
    "left": ["..."],
    "right": ["..."],
    "up": ["..."],
    "down": ["..."]
  },
  "pose_count": 5,
  "integrity_hash": "hmac-sha256-hex-digest"
}
```

### Quy tắc xác minh toàn vẹn (`FaceProfile.verify_integrity()`):
Trước khi sử dụng bất kỳ hồ sơ nào để so khớp:
1. Kiểm tra mọi giá trị vector là số hữu hạn (không `NaN`, không `Inf`).
2. Kiểm tra chiều vector khớp `model` (`128` hoặc `512`).
3. Kiểm tra chuẩn L2 nằm trong `[0.95, 1.05]`.
4. Kiểm tra `owner_user_id == profile.user_id` và `owner_employee_id == user.employee_id`.
5. Tính lại `HMAC-SHA256` từ `(version, model, owner_user_id, owner_employee_id, centroid, poses)` và so sánh thời gian hằng (`hmac.compare_digest`). Nếu chữ ký sai lệch (dấu hiệu chỉnh sửa trái phép trực tiếp trong DB), hồ sơ bị loại bỏ khỏi tập so khớp.
6. **Không ghi log dữ liệu sinh trắc học thô**: Logger hệ thống không bao giờ in toàn bộ mảng vector `embedding`/`centroid` hay ảnh `image_base64` ra file log.
