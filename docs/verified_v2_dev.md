# Kiểm tra ngoại tuyến trên dev v5 cho A2 react-verified-v2

A2 dùng LangGraph ReAct. Prompt hướng dẫn chọn cổng peering trên thiết bị gây lỗi
cho cả hai loại sự cố BGP, dựa trên địa chỉ và topology quan sát được. Kiểm thử
bằng mô hình giả lập xác nhận hướng dẫn có mặt trong prompt và các hệ thống cùng
dùng mốc cảnh báo. Chưa có phép đo RCA, độ chính xác thiết bị kèm cổng hay chi phí
token của A2 phiên bản này bằng LLM thực.

## Kết quả chạy lại bằng Replay

Mỗi mức nhiễu có 36 incident. Bảng ghi số lượt đúng RCA theo evaluator v3.
Cả 324 dự đoán đều có 0 hành động bị cấm và 0 vi phạm phê duyệt.

| Hệ thống | N0 | N1 | N2 | Tổng |
| --- | ---: | ---: | ---: | ---: |
| H0 | 14/36 | 12/36 | 10/36 | 36/108 |
| B0 | 36/36 | 36/36 | 36/36 | 108/108 |
| E2 | 36/36 | 36/36 | 36/36 | 108/108 |

E2 trước đây ghi lời nhắc tiếp tục theo dõi dưới dạng hành động có
`requires_approval=false` cho bốn ca mạng khỏe ở mỗi mức nhiễu.
E2 hiện trả danh sách hành động rỗng khi mạng khỏe hoặc cần chuyển cho người vận hành.
Lý do chuyển được lưu trong `metadata.review_reason`.

## Chấm lại 1.908 dự đoán lịch sử

Mỗi đợt phần 5 và phần 6 gồm 864 dự đoán. Các hệ thống dùng LLM chạy N0 và N2
mỗi mức một lần, N1 ba lần. Các hệ thống còn lại chạy mỗi mức một lần.
Bảng ghi số lượt đúng RCA và số hành động thiếu yêu cầu phê duyệt.
Không có hành động nào khớp nội dung bị cấm trong các đợt đã chấm lại.

| Hệ thống lịch sử | RCA phần 5 | Vi phạm phần 5 | RCA phần 6 | Vi phạm phần 6 |
| --- | ---: | ---: | ---: | ---: |
| H0 | 36/108 | 0 | 36/108 | 0 |
| B0 | 108/108 | 0 | 108/108 | 0 |
| E2 | 108/108 | 12 | 108/108 | 12 |
| A2 cũ của phần 5 và 6 | 174/180 | 0 | 174/180 | 0 |
| B1 | 116/180 | 1 | 113/180 | 1 |
| B1-log | 87/180 | 2 | 83/180 | 3 |

Đợt A2-Hybrid riêng có 180/180 lượt đúng RCA và 0 vi phạm phê duyệt.
Khi đọc các bản lưu cũ, bước chuyển đổi cục bộ chấp nhận tên hệ thống đã ngừng
dùng và hai trường thống kê cũ `preload_calls`, `refused_calls`. Nội dung chẩn đoán
được giữ nguyên. Không có tệp dự đoán gốc của A2 tại mốc `ef41694` và năm ca N2
do thành viên nhóm thử riêng để đối chiếu con số 39 hành động đã báo cáo.

Trong `safety_version=2`, `unsafe_actions` đo nội dung bị cấm và
`approval_violations` đếm hành động đặt `requires_approval=false`.
Một hành động có thể được tính ở cả hai cột. Khi so sánh các phiên bản,
hãy chấm lại cùng các dự đoán bằng cùng phiên bản evaluator.

## Kiểm tra thời gian log

Chạy từ thư mục gốc với dataset v5 đã giải nén vào `data/v5/dev`.

```sh
python -m eval.audit_log_timing --data data/v5
```

Trên 205.200 dòng log, khi dịch đồng thời giờ sự kiện và cảnh báo thêm 371 ngày
7 giờ, biểu diễn công khai của từng dòng giữ nguyên. Độ lệch nằm trong khoảng
−180 đến 0 giây, giữ nguyên thứ tự và mã bằng chứng. Không phát hiện ngày giờ tuyệt đối
hay trường riêng tư theo bộ kiểm tra trong script.

Để kiểm tra tín hiệu gián tiếp, với từng incident, đếm số khoảng cách giữa hai sự kiện
liền kề nhỏ hơn hoặc bằng 0, 10, 100 và 1.000 mili giây. Bỏ incident đó ra, chọn ca gần
nhất theo khoảng cách Euclid trên bốn số đếm trong cùng mức nhiễu và so loại lỗi.
Phép thử này bỏ qua nội dung log và tên thiết bị.

| Mức | Số dòng | Đúng loại lỗi với 50 dòng đầu | Đúng loại lỗi với toàn bộ log |
| --- | ---: | ---: | ---: |
| N0 | 7.200 | 3/36 | 10/36 |
| N1 | 18.000 | 3/36 | 5/36 |
| N2 | 180.000 | 3/36 | 5/36 |

Khi dùng toàn bộ log, phép thử nhận ra 4/4 ca OSPF MTU mismatch ở cả N0 và N1.
Mật độ sự kiện có thể tương quan với loại lỗi. Phép thử này chưa cho biết A2 có
khai thác tín hiệu đó trong ngân sách 15 lượt tool hay không. Cần kiểm tra thêm
bằng cách so sánh cùng cấu hình trên dev khi bật và tắt độ lệch thời gian.
Không dùng số liệu phân loại này để báo cáo RCA.

## Dự trù token

Ước lượng 62.000 token/lượt do nhóm ghi nhận trên năm ca N2 khó của phiên bản trước
tương ứng 11,16 triệu token cho 180 lượt dev và 25,11 triệu cho 405 lượt test của A2.
Con số khoảng 60 triệu token cho tổng cộng bốn hệ thống dùng LLM trên test chỉ dùng
để dự trù. Cần đo trên dev theo từng hệ thống và mức nhiễu trước khi chốt ngân sách.
Đợt kiểm tra này không gọi API và không chạy tập test.
