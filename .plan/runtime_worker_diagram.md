# Plan: Làm rõ sơ đồ runtime worker và remote compute

> **Task ID:** `runtime_worker_diagram` · **Issues:** — · **Spec:** `docs/arch/01-context-and-runtime.md`
> **Conflict verdict:** PARALLEL-SAFE · **Status:** Done (26-11-28)

## 1. Context (facts)
- Sơ đồ hiện gộp bảng OLTP và hàng đợi vào một nút PostgreSQL, và không thể hiện polling remote (`docs/arch/01-context-and-runtime.md:68`).
- API ghi job vào BullMQ; `enqueue_and_wait` đọc trạng thái và kết quả từ queue (`usfds-infra/src/usfds_infra/job_queue/bullmq_queue.py:101`, `:128`). Worker tiêu thụ các queue (`usfds-worker/src/usfds_worker/main.py:112`).
- Server chạy `RemoteTrainingPoller` độc lập với worker; poller gọi provider, sau đó lưu trạng thái terminal (`usfds-server/src/usfds_server/services/remote_poller.py:35`, `:52`). Modal submit trả external job ID, poll trả trạng thái/kết quả (`usfds-infra/src/usfds_infra/compute/modal_provider.py:148`, `:182`).

## 2. Goal, scope verdict & non-goals
- **Goal:** Sơ đồ §4 thể hiện rõ nhóm worker, BullMQ trung gian và polling remote đúng as-built.
- **Scope:** OK — một sơ đồ kiến trúc, không thay đổi hành vi.
- **Non-goals / omitted:** Không đổi code, schema, API, hay các sơ đồ khác; không giả định remote provider dùng BullMQ.
- **Assumptions:** Nhóm worker là nhóm khái niệm, không hàm ý cùng process hoặc cùng cơ chế giao tiếp.

## 2.5 Design & Approach
### Diagram(s)
```mermaid
flowchart LR
    Client["usfds-web"] -->|"HTTP REST"| API
    Client -.->|"Presigned PUT/GET"| S3["RustFS / S3"]
    subgraph Server["usfds-server"]
        API["FastAPI / dispatch"]
        Poller["RemoteTrainingPoller"]
    end
    subgraph PG["PostgreSQL"]
        DB["OLTP tables"]
        Queue["BullMQ queues<br/>(bullmq schema)"]
    end
    subgraph Workers["Workers / compute"]
        W["usfds-worker<br/>(BullMQ consumer)"]
        Remote["Remote provider worker<br/>(Modal CPU / GPU)"]
    end
    API -->|"OLTP SQL"| DB
    API -->|"enqueue job"| Queue
    API -.->|"enqueue_and_wait: poll status / result"| Queue
    W -->|"poll and lock job"| Queue
    Queue -->|"deliver job"| W
    W -->|"completion / failure"| Queue
    W -->|"update job / facts"| DB
    W -->|"read/write Parquet & models"| S3
    API -->|"submit job spec + presigned URLs"| Remote
    Remote -.->|"external job ID"| API
    Poller -->|"poll external job ID (default: 15 s)"| Remote
    Remote -.->|"status / result"| Poller
    Poller -->|"update terminal status"| DB
    Remote -.->|"presigned GET/PUT, no storage credentials"| S3
```

### Key decisions & contracts
| Area | Decision / Contract | Rationale / Notes |
|---|---|---|
| Worker | Nhóm chung chỉ là phân loại khái niệm | Dedicated BullMQ worker và remote provider vẫn độc lập. |
| Queue | BullMQ nằm trong PostgreSQL `bullmq` schema | API enqueue; worker lấy/lock và hoàn tất; request/reply đọc trạng thái/kết quả qua queue. |
| Remote | Server submit, nhận external job ID và poll provider | Chỉ remote training hiện được hỗ trợ; provider không tiêu thụ BullMQ. |
| API / RBAC / schema / config | Không thay đổi | Chỉ tài liệu. |

### Edge cases, concurrency & failure handling
- Giữ nguyên thông tin timeout/retry hiện có; không vẽ kết quả remote như callback hoặc BullMQ.
- Presigned storage URLs không truyền S3/DB credentials cho remote (`INV-004`).

## 3. Files
| Action | File | Milestone | Note |
|---|---|---|---|
| create | `.plan/runtime_worker_diagram.md` | M1 | Kế hoạch |
| modify | `docs/arch/01-context-and-runtime.md` | M1 | Chỉ sơ đồ §4 và comment ngày |

## 4. Dependencies & conflicts
| # | Check | Answer |
|---|---|---|
| D1 | Needs unfinished task? | No |
| D2 | Needed by unfinished task? | No |
| C1 | Modified files owned by in-progress task? | No; `docs_dashboard_architecture_review` sở hữu code dashboard, không sở hữu tài liệu này. |
| C2 | Hot-spot files touched | — |
| C3 | Schema change | No |
| C4 | Public contract change | No |
| C5 | Shared UI shell change | No |

## 4.5 System Invariant & Blast-Radius Impact
| Check | Touched? | How preserved |
|---|---|---|
| Auth / Project / OWN (`INV-001..003`) | No | Không đổi code. |
| File I/O / remote credentials (`INV-004`) | Yes | Sơ đồ giữ presigned URLs, không gửi credentials. |
| Principles (`P-01..04`) | No | Mô tả as-built, không đổi routing hoặc dependency. |
| Layering / PG / large data (`INV-005..007,016`) | No | Không đổi code/schema. |
| Queue / delete / concurrency (`INV-008,011,012`) | Yes | Phân biệt queue, DB và polling remote không giữ DB session qua network. |
| Shared Contracts (`C1–C5`) & formulas (`INV-009,010,013`) | No | Không đổi contracts/artifacts. |
| Frontend (`INV-014`) | No | Không đổi frontend. |
| Architecture doc-sync (`INV-015`) | Yes | Cập nhật đúng tài liệu runtime với comment ngày. |

## 5. Acceptance tests
| Milestone | Test | Given | When | Then | Covers |
|---|---|---|---|---|---|
| M1 | Kiểm tra sơ đồ §4 | Runtime client–server | Đọc sơ đồ | Nhóm chung chứa hai worker; BullMQ PostgreSQL là trung gian enqueue, consume và request/reply; server submit và poll remote; storage giữ presigned URLs. | Yêu cầu người dùng |
| M1 | Kiểm tra Mermaid | Sơ đồ §4 được chỉnh | Render/kiểm tra cú pháp theo tooling sẵn có | Sơ đồ hợp lệ, các nhãn và hướng mũi tên dễ đọc. | Yêu cầu người dùng |

## 6. Milestones & to-do
- [x] **M1 — Cập nhật sơ đồ runtime**
  - [x] [docs] Chỉnh §4 sau khi người dùng duyệt; thêm comment `[26-11-28]`.
  - [x] [verify] Đối chiếu luồng as-built; kiểm tra cú pháp Mermaid bằng dependency hiện có.

Checkpoint: 26-11-28 M1 done — Mermaid parse PASS; đối chiếu queue/poller với code; chưa kiểm tra bố cục render.

## 7. Review hotspots
- `docs/arch/01-context-and-runtime.md:71` (M1): hướng queue, polling remote và ranh giới storage; kiểm tra trực tiếp so với code.

## 8. Open questions
- —

## 9. Manual E2E verification
- —
