# AIT3040 — V1 dự báo quỹ đạo và đánh giá nguy cơ tương tác tàu

V1 là hệ thống nghiên cứu/học phần: từ lịch sử AIS-like của hai tàu, dự báo quỹ đạo 15 phút bằng Residual-GRU M5a, rồi tính điểm nguy cơ CC-DRI V4. Demo phát lại fixture synthetic năm tàu trên bản đồ. **Risk Score không phải xác suất va chạm**; hệ thống chưa được chứng nhận để cảnh báo hàng hải hoặc thay thế quyết định của thuyền viên.

## Phương pháp và kiến trúc

Nghiên cứu dùng 2.400 encounter mô phỏng Yang Lei. Nhóm gộp Train và Validation của tác giả thành Development 1.680 encounter để thực hiện 5-Fold Cross-Validation, đồng thời giữ nguyên Test tác giả gồm 720 encounter để đánh giá cuối cùng. Trong protocol hiện tại, Test không tham gia training, fit scaler, chọn checkpoint hoặc hiệu chỉnh threshold. Chi tiết phương pháp và lưu ý về mức độ độc lập của đánh giá nằm trong [Phương pháp nghiên cứu](docs/RESEARCH_METHODOLOGY.md).

Backend FastAPI quản lý replay, history theo thời gian UTC, dự báo và risk; frontend React/Leaflet hiển thị bản đồ và kết quả. M5a có **15.390 tham số**, nhận **10** mốc history và dự báo **15** mốc; CV là baseline. Projection và QC kiểm soát động học. CC-DRI V4 dùng Predicted CPA, Current CPA và rule heuristic. Package V1, runtime lock **117 source** và trusted pin xác minh integrity khi nạp. Ngưỡng M5a **0,495**, CV **0,555**, so sánh `>=`; Contract V1 được giữ nguyên.

Cấu trúc chính: `backend/` API; `frontend/` giao diện; `src/` loader, model, risk và runtime; `scripts/` khởi động và runner nghiên cứu; `configs/`, `contracts/`, `tests/`; `artifacts/models/v1/` package tối thiểu; `artifacts/manifests/` lock/pin; `docs/` phương pháp, kết quả và thiết kế. Dataset đầy đủ cùng artifact training/benchmark có checksum được cung cấp riêng, không nằm trong Git.

## Kết quả chính thức

| Author Test | CV | Final M5a |
|---|---:|---:|
| ADE (NM) | 0.148030 | 0.110555 |
| FDE (NM) | 0.301214 | 0.227851 |
| Recall | 0.896000 | 0.941333 |
| F1 | 0.878431 | 0.909794 |
| ROC-AUC | 0.939741 | 0.957813 |
| Severe QC | 0 | 0 |

**SCIENTIFIC_BENCHMARK_STATUS: BENCHMARK_FAIL**, vì CV recall 0,896 thấp hơn gate 0,90 đã cố định trước Test. M5a đạt các tiêu chí áp dụng cho mô hình đề xuất; không thay threshold hay gate sau khi xem Test. Hạn chế nổi bật: M5a recall Overtaking 82,93%, FPR Head-on 23,46%. Xem [kết quả đầy đủ](docs/EXPERIMENTAL_RESULTS.md).

## Cài đặt và chạy demo

Cần Windows, Python 3.12, Node.js/npm. Tại root repository, cài dependency theo [requirements-dev.txt](requirements-dev.txt) và frontend lockfile:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
Set-Location frontend
npm ci
Set-Location ..
Copy-Item .env.example .env
```

Đặt `AIT3040_PYTHON` trong `.env` tới Python của môi trường và kiểm tra đường dẫn package/pin. Không đưa `.env`, môi trường ảo hoặc `node_modules` vào Git. Từ root repository, mở hai PowerShell:

```powershell
.\scripts\start_backend.ps1
# PowerShell thứ hai
.\scripts\start_frontend.ps1
```

Mở `http://127.0.0.1:5173/`, chọn **S5 nhiều tàu**, bắt đầu replay, SEEK đến phút 15 rồi chọn cặp A–B để dự báo, hoặc đánh giá cả 10 cặp. Chỉ đánh giá risk khi **PAUSED**. Fixture đã kiểm: phút 15 có 1 alert/9 no-alert, A–B risk 0,964387; phút 9 có 4 cặp unavailable do thiếu history. Unavailable không đồng nghĩa no-alert.

## Tái lập nghiên cứu

Cần DATASET_FINAL, supplementary Yang Lei và artifact split/fold/OOF/calibration có checksum được cung cấp riêng. Quy trình: dựng manifest author/fold bằng `scripts/build_yanglei_cv_manifest.py`; chạy `scripts/run_yanglei_cv.py`; hiệu chỉnh OOF bằng `scripts/calibrate_yanglei_oof.py`; train final bằng `scripts/run_yanglei_final.py`; sau khi khóa model/ngưỡng và cấp quyền Author Test, đánh giá bằng `scripts/benchmark_yanglei_author_test.py`. Dùng `--help` để xem tham số và cung cấp đường dẫn ngoài repo. Không dùng Test để điều chỉnh model hay threshold. Luồng run mới đã được kiểm bằng fixture; chưa tái lập toàn bộ một run khoa học mới sau hợp nhất.

## Tài liệu và nguồn

- [Phương pháp nghiên cứu](docs/RESEARCH_METHODOLOGY.md)
- [Kết quả thực nghiệm và hạn chế](docs/EXPERIMENTAL_RESULTS.md)
- [Thiết kế hệ thống và demo](docs/SYSTEM_DESIGN.md)
- [Contract V1](contracts/integration_contract.md) và [API schema](contracts/api_contract.yaml)

Yang Lei (杨磊), 2026, *Research data and code for: COLREGs-Constrained Dynamic Collision-Risk Assessment for Complex Ship Encounters Using AIS-Based Trajectory Prediction*, [Mendeley Data Version 1](https://data.mendeley.com/datasets/zbn3b9ppn2/1), DOI [10.17632/zbn3b9ppn2.1](https://doi.org/10.17632/zbn3b9ppn2.1), giấy phép [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Nhóm dùng AIS-like mô phỏng, xử lý thành tensor/manifest, thực hiện 5-fold và tự huấn luyện M5a; weights không phải checkpoint của tác giả. Ghi công không hàm ý tác giả bảo trợ dự án. Quyền công bố code, weights, package và điều khoản dependency cần chủ sở hữu dự án xác nhận trước khi phát hành công khai.
