# 📚 Tài Liệu Hệ Thống — FaceGate AI

Chào mừng đến với trung tâm tài liệu kỹ thuật của **FaceGate AI** — Hệ thống Kiểm soát Ra vào Cửa thông minh bằng Nhận diện Khuôn mặt (Zero-Trust Face Access Control System).

---

## 🗂️ Mục lục tài liệu

| Tài liệu | Đường dẫn | Nội dung chính | Đối tượng |
| :--- | :--- | :--- | :--- |
| **Kiến trúc hệ thống & Bảo mật** | [`architecture/SYSTEM_ARCHITECTURE.md`](./architecture/SYSTEM_ARCHITECTURE.md) | Kiến trúc 4 microservices, JWT/RBAC, Virtual Door State Machine, Hardware Relay, RTSP Worker, Incident SLA Engine | Kiến trúc sư, Dev, Hội đồng bảo vệ |
| **AI Sinh trắc học & Anti-Spoofing (PAD)** | [`ai/BIOMETRIC_AND_ANTI_SPOOFING.md`](./ai/BIOMETRIC_AND_ANTI_SPOOFING.md) | Pipeline 10 bước, 6 trạng thái chuẩn hóa, YuNet+SFace / ArcFace, L2 Normalization, Multi-Signal PAD, HMAC-SHA256 | Kỹ sư AI, Chuyên gia bảo mật |
| **Đặc tả API & WebSocket** | [`api/API_REFERENCE.md`](./api/API_REFERENCE.md) | Chi tiết 18 nhóm REST API Backend (`:8000`), AI Service (`:8001`), Device Service (`:8002`) và WebSocket (`/ws/events`) | Frontend/Backend Dev, Integrator |
| **Thiết kế Cơ sở dữ liệu** | [`database/DATABASE_SCHEMA.md`](./database/DATABASE_SCHEMA.md) | Sơ đồ ERD 18 bảng PostgreSQL, cấu trúc embedding v3 + HMAC, Migrations `001–008`, Composite Indexes | DBA, Backend Dev |
| **Triển khai & Vận hành** | [`deployment/DEPLOYMENT_GUIDE.md`](./deployment/DEPLOYMENT_GUIDE.md) | Cài đặt Windows/Docker, cấu hình `.env` sản xuất, Prometheus `/metrics`, Backup DB, Troubleshooting | DevOps, SysAdmin |
| **Chiến lược & Hướng dẫn Kiểm thử** | [`testing/TESTING_GUIDE.md`](./testing/TESTING_GUIDE.md) | 38+ automated unit/security tests, ma trận kiểm thử sinh trắc học & giả mạo, kiểm tra Frontend TypeScript | QA, Tester, Dev |
| **Quy trình Chức năng** | [`FUNCTIONAL_WORKFLOW.md`](./FUNCTIONAL_WORKFLOW.md) | Đặc tả chi tiết luồng nghiệp vụ chức năng hệ thống | BA, PM, Dev |
| **Quy tắc Lập trình** | [`CODING_STANDARDS.md`](./CODING_STANDARDS.md) | Quy ước đặt tên, cấu trúc code Python/TypeScript/SQL, Git workflow, Code Review checklist | Toàn đội phát triển |

---

## ⚡ Tham chiếu nhanh các cổng dịch vụ

| Dịch vụ | URL mặc định | Ghi chú |
| :--- | :--- | :--- |
| **Frontend Web UI** | `http://localhost:3000` | Next.js 16.3 + React 19 + MediaPipe 478D |
| **Backend REST API** | `http://localhost:8000` | Swagger UI tại `/api/v1/openapi.json` khi `DEBUG=True` |
| **AI Microservice** | `http://localhost:8001` | Yêu cầu header `X-Internal-Service-Key` |
| **Device Service** | `http://localhost:8002` | Điều khiển relay (`SIMULATION` / `HTTP_RELAY` / `MQTT`) |
| **PostgreSQL** | `localhost:5432` | CSDL `facegate_ai` |
| **Redis** *(tùy chọn)* | `localhost:6379` | WebSocket Pub/Sub & Alert Throttling (có fallback local) |
