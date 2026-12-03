# Tài liệu Khóa luận — USFDS

Thư mục này lưu trữ các **tài liệu thiết kế và diagram chính thức** phục vụ viết báo cáo khóa luận tốt nghiệp, tách biệt hoàn toàn với hệ thống tài liệu kỹ thuật dành cho AI agent và lập trình viên trong [`../docs/`](../docs/arch/README.md).

## Phân tách vai trò tài liệu

| Thư mục | Mục đích | Định dạng diagram |
|---|---|---|
| [`docs/arch/`](../docs/arch/README.md) | Source of truth kiến trúc as-built cho AI agent (`usfds-plan`, `usfds-review`) và code review | **Mermaid** (text-first, nhẹ, diff sạch) |
| `thesis/` | Tài liệu & hình vẽ chính thức phục vụ báo cáo khóa luận | **Draw.io (`.drawio`)** + ảnh xuất `.png` / `.svg` |

## Cấu trúc hiện tại

- [`diagrams/initial-design/`](diagrams/initial-design/) — Thiết kế hệ thống ban đầu sau giai đoạn khảo sát (từ Google Drive `3. Design`, giữ nguyên bản):
  - [`diagrams/initial-design/design-stage-diagrams.drawio`](diagrams/initial-design/design-stage-diagrams.drawio) — File nguồn Draw.io gốc gồm 10 trang.
  - Các ảnh PNG đã xuất trong [`diagrams/initial-design/`](diagrams/initial-design/).
- [`diagrams/as-built/`](diagrams/as-built/) — Các diagram kiến trúc hiện thực (as-built) đồng bộ từ `docs/arch/` cho báo cáo khóa luận:
  - [`diagrams/as-built/as-built-diagrams.drawio`](diagrams/as-built/as-built-diagrams.drawio) — File Draw.io tổng hợp gồm **5 trang**:
    1. `System Context and Runtime` — System Context, Client–Server–Worker + Modal Remote Compute & Local Desktop Mode.
    2. `Logical Clean Architecture and Pluggable Infra` — Clean Architecture 5 packages, Dependency Inversion (`P-04`), Ports & Adapters (`P-02`: Local vs. Distributed/External Infra), và DB-Free Execution Boundary (`P-03`, `INV-004`, `INV-005`).
    3. `Two-Tier Data Prep and Training Flow` — Two-Tier Data Preparation (`BR-DM-07`), Temporal Anti-Leakage (`INV-009`), Two-Tier Feature Compiler (DuckDB + Python Sandbox), và Multi-Modal Training & Model Bundle (`C1–C4`).
    4. `Hybrid Detection Warehouse and Overlay` — Batch Hybrid Detection (`BR-DT-07`), Fact Warehouse (`C5`), Non-Blocking Graph/OLAP Sync (`INV-008`), và Investigation / Insight Real-Time Overlay.
    5. `Data Model ERD (30 ORM Tables)` — ERD 30 bảng ORM chia theo 6 Bounded Contexts (đồng bộ với [`docs/arch/04-data-model-erd.md`](../docs/arch/04-data-model-erd.md)).
