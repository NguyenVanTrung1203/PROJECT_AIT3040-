# Thiết kế hệ thống V1

## Kiến trúc và luồng dữ liệu

```mermaid
flowchart LR
  A[Yang Lei AIS-like / demo fixture] --> B[Loader và history as-of]
  B --> C[CV hoặc Residual-GRU M5a]
  C --> D[Projection và kinematic QC]
  D --> E[CC-DRI V4 / ngưỡng theo model]
  E --> F[FastAPI / Contract V1]
  F --> G[React + Leaflet]
```

Nghiên cứu và demo cùng dùng kiến trúc M5a, projection, QC và CC-DRI V4. Nghiên cứu dùng author episode ID/5-fold và artifact riêng; demo chạy fixture synthetic năm tàu. Fixture không là dữ liệu huấn luyện hoặc benchmark. Backend quản lý replay session, snapshot, history as-of, forecast/risk và alert state. Frontend hiển thị bản đồ, tàu, đường history/forecast và kết quả khi người dùng chọn cặp. Runtime demo V1 đánh giá thủ công khi PAUSED; trạng thái thiếu history là unavailable, không phải no-alert.

## Dự báo và kiểm soát động học

M5a nhận history `[B,10,4]` từ phút −9…0: East/North tương đối anchor (NM) và vận tốc East/North (knots). GRU một lớp hidden 48, head 48→96→30, 15.390 tham số; output residual `[B,15,2]`. CV baseline lấy vận tốc anchor để tính displacement phút +1…+15. Sau inverse-scaling, cộng residual + CV + anchor một lần để ra common EN, rồi project theo giới hạn động học. QC kiểm tốc độ, thay đổi tốc độ và góc quay; severe QC trong benchmark bằng 0. Các ngưỡng và thứ tự projection theo [model_config.yaml](../configs/model_config.yaml), [projection_config.yaml](../configs/projection_config.yaml) và source [pipeline.py](../src/models/pipeline.py). Scaler input và residual được fit độc lập chỉ trên logical Train của fold hoặc toàn Development ở final run.

## CC-DRI V4 và quyết định

Từ hai quỹ đạo common EN, risk engine tính Current CPA, Predicted CPA trên 15 vị trí tương lai và rule heuristic từ history. `score = 0,68 × Predicted-CPA component + 0,12 × Current-CPA component + 0,20 × Rule component`. Điểm nằm trong [0,1] nhưng không phải xác suất va chạm. Rule/role là proxy từ lịch sử SOG/COG, không là kết luận pháp lý COLREGs. Threshold được hiệu chỉnh trên Development OOF: M5a **0,495**, CV **0,555**, comparator `>=`. Chỉ phát quyết định khi dữ liệu/model/threshold hợp lệ; thiếu history hoặc binding sai trả unavailable. API không tự dùng ground truth tương lai tại runtime.

## Backend, frontend và Contract

FastAPI cung cấp replay, track và runtime forecast/risk qua Contract V1. Tham số thời gian dùng UTC; snapshot và batch được ràng buộc bởi session/generation/anchor, tránh tái dùng kết quả sau SEEK/RESET. Frontend React/Leaflet dùng simulation clock, hiển thị trạng thái VALID/INSUFFICIENT_DATA/STALE, 10 điểm history và 15 điểm forecast khi đủ dữ liệu. PAUSED cho phép đánh giá một cặp hoặc cả 10 cặp; PLAY phát lại tracks. Contract chi tiết ở [integration contract](../contracts/integration_contract.md) và [API schema](../contracts/api_contract.yaml); tài liệu này không sao chép schema.

## Model Package và integrity

Package tối thiểu tại `artifacts/models/v1` chứa weights final epoch **45**, input/residual scaler, candidate/runtime manifest, calibration result và benchmark completion. Candidate manifest giữ dấu vết lúc đóng gói; runtime manifest ghi activation demo V1 hiện hành và `BENCHMARK_FAIL`. Runtime lock tại `artifacts/manifests/v1_runtime_lock.json` băm 117 source và từng artifact; trusted pin nằm ngoài package ở `v1_runtime_pin.json` và pin SHA trong source cấu hình. Loader kiểm tra inventory, SHA, checkpoint provenance, model shape/15.390 tham số, scaler, ngưỡng và identity trước khi dùng. Contract V1 không bị đổi. Đây là kiểm soát tính toàn vẹn file trong môi trường cục bộ, không là chứng nhận an toàn hệ thống.

## Cài đặt và demo

Trên Windows với Python 3.12, cài [requirements-dev.txt](../requirements-dev.txt), Node.js/npm; trong `frontend` chạy `npm ci`. Sao chép [.env.example](../.env.example) thành `.env`, chọn interpreter và giữ đường dẫn package/pin tương đối hoặc trỏ tới bản sao hợp lệ. Từ root repository chạy `scripts/start_backend.ps1` và `scripts/start_frontend.ps1` trong hai PowerShell, mở `http://127.0.0.1:5173/`. Chọn S5 nhiều tàu, bắt đầu replay, SEEK đến phút 15, chọn A–B rồi forecast; có thể đánh giá tất cả 10 cặp. Đã quan sát risk A–B 0,964387 và 1 alert/9 no-alert trong fixture; giá trị này không phải cam kết cho AIS thực. Môi trường nghiên cứu, không dùng cho cảnh báo hàng hải chính thức.

Xem [phương pháp](RESEARCH_METHODOLOGY.md), [kết quả](EXPERIMENTAL_RESULTS.md) và [README](../README.md).
