# Phương pháp nghiên cứu V1

## Bài toán và dữ liệu

Hệ thống dự báo 15 vị trí tương lai của hai tàu từ 10 mốc lịch sử, sau đó tính điểm nguy cơ tương tác bằng CC-DRI V4. Dự báo quỹ đạo và phân loại nguy cơ là hai bước khác nhau: Residual-GRU học vị trí tương lai, còn nhãn nguy cơ dùng cho hiệu chỉnh ngưỡng và đánh giá. Điểm nguy cơ không phải xác suất va chạm vật lý.

Nguồn là 2.400 encounter AIS-like mô phỏng của [Yang Lei, Mendeley Data v1](https://doi.org/10.17632/zbn3b9ppn2.1), mỗi encounter có hai tàu. Dữ liệu gốc có bốn tình huống `head_on`, `crossing_port`, `crossing_starboard`, `overtaking`; đó là nhóm tình huống mô phỏng, không phải phán quyết COLREGs pháp lý. Metadata `scenario` và `high_risk_label` thuộc dữ liệu tác giả. Generator gắn nhãn 1 khi khoảng cách nhỏ nhất của hai tàu trong 15 mốc tương lai nhỏ hơn 0,50 NM, hoặc nhỏ hơn 0,80 NM đồng thời có `rule_violation_true=1`; dấu so sánh là `<`. Nhãn 0 không đạt hai điều kiện đó. Nhãn đo nguy cơ theo kịch bản mô phỏng, không xác nhận va chạm vật lý. Công thức đã được kiểm toán từ mã sinh và đối chiếu 2.400 encounter, 0 sai khác; các nhãn không phải target của GRU.

## Tiền xử lý và phân chia

Mỗi tàu có history phút −9…0 và target phút +1…+15. Tensor đầu vào `[10,4]` gồm vị trí East/North tương đối anchor (NM), vận tốc East/North (knots); target là displacement tương lai `[15,2]`. Hai tàu của một encounter luôn ở cùng phân hoạch. Tọa độ dự báo được đưa về common East/North (NM) trước khi tính khoảng cách cặp tàu. Input và residual scalers chỉ fit trên dữ liệu Train được phép của từng lần huấn luyện.

Nhóm hợp nhất Train (1.440) và Validation (240) của tác giả thành Development 1.680 encounter, giữ nguyên Test tác giả 720 encounter. Development và Test không giao nhau theo author episode ID. Trên Development dùng 5-fold stratified theo `(scenario, high_risk_label)`, seed 20261110: mỗi fold có 1.344 Train và 336 Validation encounter; mỗi encounter xuất hiện đúng một lần ở Validation. Phân hoạch được kiểm chứng trên 2.400 ID, không có sai khác. Hai tàu của mỗi encounter luôn thuộc cùng phân hoạch.

## Mô hình và huấn luyện

M5a là Residual-GRU một lớp, hidden 48, head 48→96→30, tổng **15.390 tham số**. Constant Velocity (CV) dùng vận tốc tại anchor: `CV(k)=v_anchor × k/60` NM. M5a học residual giữa displacement thật và CV, rồi inverse-scale, cộng CV và anchor một lần. Dự báo đi qua projection động học và QC. Loss là tổng MSE residual chuẩn hóa, MSE vị trí vật lý, sai số vận tốc, sai số đổi vận tốc và penalty động học; trọng số trong [model_config.yaml](../configs/model_config.yaml) và implementation [loss.py](../src/training/loss.py). AdamW: learning rate 0,0025, weight decay 0,0001, batch 256. Mỗi fold khởi tạo mô hình và scaler độc lập từ đầu, chọn best checkpoint theo Validation ADE sau projection với severe QC=0; tối đa 45 epoch, tối thiểu 25, patience 8.

CV baseline dùng cùng history, anchor, horizon, projection, QC và quy trình tính risk để so sánh công bằng. Năm fold sinh OOF prediction cho 1.680 Development encounter. OOF calibration quét threshold 0…1 bước 0,005 theo `score >= threshold`; giữ recall ≥0,90, tối đa F1, hòa thì recall cao hơn và threshold thấp hơn. Ngưỡng được chọn: CV **0,555**, M5a **0,495**. CC-DRI V4 kết hợp Predicted CPA 0,68, Current CPA 0,12 và rule component 0,20; role/rule suy ra từ lịch sử, là heuristic. Không dùng Real AIS hoặc Synthetic AIS nhóm bổ sung trong protocol này.

Sau CV, final M5a được khởi tạo và huấn luyện từ đầu; hai scaler được fit trên toàn bộ Development 1.680 encounter (3.360 tàu). Số epoch final là **45**, bằng median best epoch của năm fold. Test không dùng để chọn epoch, checkpoint hay threshold.

## Đánh giá, boundary và tái lập

Author Test 720 encounter được mở sau khi khóa protocol và có quyền benchmark. ADE/FDE tính theo NM trên quỹ đạo 15 phút; risk dùng accuracy, precision, recall, F1, FPR, ROC-AUC, average precision, confusion matrix và severe QC. Gate Test được cố định trước scoring: severe QC=0, recall từng phương pháp ≥0,90, cùng các điều kiện so sánh trong [kết quả](EXPERIMENTAL_RESULTS.md). Các gate phụ thuộc Real/Synthetic AIS ngoài Yang Lei là không áp dụng, không thay bằng gate mới sau khi xem Test.

Trong **protocol hiện tại**, Test không tham gia tính loss, fit scaler, lựa chọn checkpoint, OOF calibration hoặc chọn threshold. Ranh giới sử dụng dữ liệu được kiểm theo author episode ID; việc đọc byte để kiểm checksum hoặc giải nén block Parquet không đồng nghĩa dùng giá trị feature/target Test trong các phép tính huấn luyện. Tập Test đã từng được sử dụng trong quá trình phát triển phương pháp, nên kết quả hiện tại **chưa phải đánh giá hoàn toàn độc lập với quá trình phát triển phương pháp** và chưa thay thế kiểm định trên dữ liệu bên ngoài Yang Lei. Đây là giới hạn diễn giải kết quả, không phải kết luận về leakage trong protocol hiện tại. Mức độc lập thống kê giữa các encounter mô phỏng cũng chưa được chứng minh.

Tái lập cần dataset và supplementary của tác giả, DATASET_FINAL, manifest author/fold, metadata Development và các run artifact có checksum được cung cấp riêng. Runner chính: `build_yanglei_cv_manifest.py` → `run_yanglei_cv.py` → `calibrate_yanglei_oof.py` → `run_yanglei_final.py` → `benchmark_yanglei_author_test.py`. Benchmark cần authorization riêng; Test không dùng để sửa model/ngưỡng. Source, config, split và artifact hashes được kiểm trước mỗi giai đoạn. Luồng runner đã được thử xuyên suốt bằng fixture có prediction/score giả lập; kiểm thử này **chưa thay thế việc tái lập đầy đủ một run khoa học**. Xem [kết quả](EXPERIMENTAL_RESULTS.md) và [thiết kế hệ thống](SYSTEM_DESIGN.md).
