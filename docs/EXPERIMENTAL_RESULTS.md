# Kết quả thực nghiệm V1

## Môi trường và mẫu

Protocol dùng 2.400 encounter AIS-like mô phỏng Yang Lei; Development 1.680, Author Test 720 (375 nhãn 1, 345 nhãn 0). Training fold và final sử dụng PyTorch 2.11.0+cu128, CUDA RTX 4050; thông số môi trường được pin trong [requirements.txt](../requirements.txt). Mỗi encounter có hai tàu, history 10 và forecast 15 phút. Đối chiếu chi tiết với các artifact official CV, calibration, final và benchmark có checksum lưu ngoài repository; package runtime tối thiểu trong `artifacts/models/v1` không chứa toàn bộ prediction/score nghiên cứu.

## Cross-Validation và OOF

| Fold | Best epoch | Epoch chạy | Validation ADE (NM) | Validation FDE (NM) | Severe QC |
|---|---:|---:|---:|---:|---:|
| 1 | 44 | 45 | 0.121353 | 0.253869 | 0 |
| 2 | 45 | 45 | 0.112610 | 0.234768 | 0 |
| 3 | 45 | 45 | 0.115785 | 0.243667 | 0 |
| 4 | 45 | 45 | 0.115654 | 0.242529 | 0 |
| 5 | 43 | 45 | 0.119064 | 0.249247 | 0 |

OOF M5a trên 1.680 encounter/3.360 tàu: ADE **0,116893 ± 0,003381 NM**, FDE **0,244816 ± 0,007230 NM** (trung bình ± độ lệch chuẩn mẫu giữa fold). Best epoch là 44, 45, 45, 45, 43; median **45**. Ba fold đạt best tại trần 45 epoch, nên chưa chứng minh hội tụ.

OOF calibration trên Development chọn CV **0,555** và M5a **0,495**, comparator `>=`, grid 201 ngưỡng. CV ADE/FDE 0,149573/0,305159 NM; M5a 0,116893/0,244816 NM. CV recall/F1/FPR 0,922374/0,905830/0,124378; M5a 0,945205/0,921023/0,116915. Confusion matrix OOF theo thứ tự TN/FP/FN/TP: CV 704/100/68/808; M5a 710/94/48/828. Đây là số liệu Development được dùng chọn threshold, có selection bias; không thay thế Test.

## Final training và Author Test

Final M5a khởi tạo mới, fit scaler trên Development, chạy 45/45 epoch và dùng checkpoint epoch 45 (SHA-256 `1df2d50fb365a2f2aafa8d6f88230fc0300b49987c138dfbc9257836d2bb7ce9`). Training total loss giảm từ 0,931977 ở epoch 1 xuống 0,437342 ở epoch 45; đó không phải loss Test. Các ngưỡng OOF được giữ nguyên khi đánh giá Test.

| Metric | CV | Final M5a |
|---|---:|---:|
| ADE (NM) | 0.148030 | 0.110555 |
| FDE (NM) | 0.301214 | 0.227851 |
| Accuracy | 0.870833 | 0.902778 |
| Precision | 0.861538 | 0.880299 |
| Recall | 0.896000 | 0.941333 |
| F1 | 0.878431 | 0.909794 |
| FPR | 0.156522 | 0.139130 |
| ROC-AUC | 0.939741 | 0.957813 |
| Average Precision | 0.933039 | 0.952368 |
| Severe QC | 0 | 0 |

Confusion matrix theo hàng nhãn thật 0/1, cột dự đoán 0/1: CV `[[291,54],[39,336]]`; M5a `[[297,48],[22,353]]`. M5a có ADE thấp hơn CV 25,316% và FDE thấp hơn 24,356% trên Test. Đây là so sánh trong cùng bộ mô phỏng.

## Bốn tình huống trên Test

| Tình huống | N (nhãn 1/0) | CV ADE/FDE (NM) | M5a ADE/FDE (NM) | CV recall/FPR | M5a recall/FPR |
|---|---:|---:|---:|---:|---:|
| crossing_port | 153 (96/57) | .117762/.238092 | .093721/.191570 | .885417/.070175 | .958333/.140351 |
| crossing_starboard | 227 (133/94) | .109933/.222483 | .091934/.188703 | .902256/.095745 | .939850/.127660 |
| head_on | 186 (105/81) | .219602/.452456 | .146773/.305225 | .952381/.345679 | .971429/.234568 |
| overtaking | 154 (41/113) | .147812/.297309 | .110983/.228148 | .756098/.115044 | **.829268**/.079646 |

Hạn chế đáng chú ý: M5a recall Overtaking **82,93%**; M5a FPR Head-on **23,46%**. FPR Crossing Port và Starboard của M5a cao hơn CV. Không chọn threshold riêng từng tình huống sau khi xem Test.

## Gate, demo và giới hạn

Gate khoa học yêu cầu recall ≥0,90 cho **mỗi** phương pháp. CV đạt **0,896000**, nên `SCIENTIFIC_BENCHMARK_STATUS: BENCHMARK_FAIL`; M5a đạt 0,941333 và các tiêu chí áp dụng cho mô hình đề xuất, nhưng không sửa điều kiện hoặc threshold sau Test. Technical benchmark/identity và severe QC đạt yêu cầu. Yang Lei Test FPR không được gọi là Real AIS FPR; các gate Real/Synthetic ngoài protocol là không áp dụng.

Demo S5 synthetic năm tàu ở phút 15 đã kiểm tra UI: 10/10 cặp, 1 ALERT, 9 NO ALERT, 0 UNAVAILABLE/FAILED; cặp A–B score 0,964387 tại ngưỡng M5a 0,495, forecast +1…+15 phút, history đủ 10 điểm. Phút 9 có 1 alert, 5 no-alert, 4 unavailable do thiếu history. Runtime/package, pin và Contract V1 qua targeted integrity tests 9/9; fixture new-run provenance/consumer 10/10. Đó là kiểm thử tích hợp, không phải tái lập đầy đủ một run khoa học mới.

Kết quả phản ánh AIS-like mô phỏng; chưa kiểm định đầy đủ trên AIS thực hoặc dữ liệu độc lập bên ngoài Yang Lei. Phạm vi kiểm thử fixture không chứng minh khả năng vận hành hàng hải; Risk Score không phải xác suất va chạm. Xem [phương pháp](RESEARCH_METHODOLOGY.md) để hiểu giới hạn về mức độ độc lập của đánh giá và [thiết kế](SYSTEM_DESIGN.md) để hiểu phạm vi demo.
