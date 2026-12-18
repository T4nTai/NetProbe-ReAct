# NetProbe Dashboard

## Mở trên Windows

Chạy từ thư mục gốc của dự án. Backend dùng Python của dự án. Frontend dùng Node.js
22.12 trở lên và npm. Trên máy đã cài đặt và build, chỉ cần chạy lệnh cuối.

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
npm.cmd --prefix demo/frontend ci
npm.cmd --prefix demo/frontend run build
.venv\Scripts\python.exe -m demo.dashboard
```

Mở [NetProbe](http://127.0.0.1:8080) trên trình duyệt. Dùng `--port 8081` nếu cổng
8080 đã được sử dụng. Nhấn Ctrl+C ở terminal khởi chạy để dừng dịch vụ. Bản build
phục vụ cả giao diện lẫn API từ loopback và dùng font đóng gói sẵn. H0 và E2 chạy
cục bộ, không cần API key.

## Thao tác

- Chọn nút hoặc đường nối để xem chi tiết. Kéo nút để sắp xếp lại, dùng **Hiển thị**
  để chọn mạng con, tên cổng hoặc ẩn nhãn. Nút đặt lại bố cục khôi phục vị trí gốc.
- Bảng tổng quan đếm thiết bị còn ít nhất một cổng hoạt động và liên kết có hai đầu
  UP. Thiết bị có cảnh báo vẫn có thể chuyển tiếp. Chỉ số OSPF đếm cặp láng giềng
  Full hai chiều. eBGP yêu cầu trạng thái Established từ cả R1 và ISP. Đây là các
  chỉ báo theo thiết kế lab, không phải kết luận nguyên nhân.
- **Nhật ký** cho phép lọc theo thiết bị, tiến trình, mức độ, nội dung và ID bằng chứng.
  Chọn một dòng để trở lại thiết bị tương ứng. Thời gian hiển thị theo trình duyệt.
- Chuyển nguồn bằng hộp chọn ở góc trên bên phải. Khi mất kết nối Live, UI báo mất
  kết nối. Không tự chuyển sang dữ liệu giả.

### Mô phỏng

Mỗi tab có một trạng thái riêng trong WebSocket. Chọn **Mô phỏng lỗi**, chọn một
trong 8 ca smoke, kiểm tra vị trí đích rồi nhấn **Bắt đầu mô phỏng**. Khôi phục bằng
tay hoặc đợi 60 giây. Ví dụ mất liên kết phía xa tại SW1 eth2 làm số liên kết UP giảm
còn 10 và OSPF Full còn 4 cặp. Mỗi tab lưu tối đa 200 sự kiện trong phiên.

Các tác động được mô hình hóa trên giao diện, cặp láng giềng và ACL. Bảng định tuyến
mô phỏng chỉ thể hiện các mạng nối trực tiếp. Dùng Replay để xem phép đo và bảng
định tuyến do FRR cung cấp. Đổi nguồn hoặc tải lại trang sẽ kết thúc phiên mô phỏng.

### Replay

Giải nén archive v3 như [README chính](../README.md). Chỉ các incident trong index
của `data/dev` được chọn. Mỗi ca chứa snapshot tại thời điểm thu thập cùng nhật ký
N0, N1 hoặc N2. Chọn một host để xem ping và traceroute đã lưu tới 3 host còn lại.
Chọn **Chẩn đoán** để chạy H0 hoặc E2. Hệ thống dùng `run_incident` với phiên riêng,
ngân sách 15 tool và trả về `PredictionRecord`. Bảng kết quả hiển thị các lời gọi đã
hoàn thành. Chọn một thiết bị trong kết quả để xem trên sơ đồ. Các nét đứt màu tím
quanh thiết bị đánh dấu những nơi hệ thống đã kiểm tra.

Dashboard không đọc nhãn, không chấm đúng sai, không ghi kết quả benchmark và
không sinh dataset. Lượt gọi dùng cho bảng giám sát tách riêng khỏi phiên chẩn đoán.

## Chuẩn bị Live cho Ubuntu

Sau khi đồng bộ code, cài requirements và build frontend trên Ubuntu hoặc sao chép
thư mục `demo/frontend/dist` đã build. Khởi động lab theo [hướng dẫn dự án](../README.md).
Từ thư mục dự án trên Ubuntu, chạy bằng tài khoản có quyền truy cập Docker.

```bash
python -m demo.dashboard --live
```

Từ Windows, tạo tunnel tới tài khoản và máy lab của bạn. Ví dụ dùng cổng 8081 để
vẫn giữ được dashboard offline ở cổng 8080.

```powershell
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:8081:127.0.0.1:8080 user@ubuntu-host
```

Mở [dashboard qua tunnel](http://127.0.0.1:8081), chọn **Live**. Mặc định chỉ đọc.
Backend dùng LiveBackend để đọc trạng thái và tối đa 50 dòng log FRR gần nhất.
Mỗi chu kỳ chờ 4 giây sau khi đọc xong. Không ping hay traceroute tự động khi
giám sát. Trạng thái thiếu telemetry được đánh dấu chưa rõ.

Điều khiển thật chỉ khả dụng trên Linux khi thêm `--enable-faults` cùng `--live`.
Chỉ dùng trên lab riêng có thể khôi phục. Không công khai dịch vụ hoặc dùng chung
với lượt thu thập dữ liệu. Dashboard kiểm tra tiến trình sinh dataset trước khi
nhận lệnh, nhưng không thể ngăn việc khởi chạy datagen từ terminal khác giữa phiên.
Mỗi lần chỉ chạy một ca smoke đã định nghĩa sẵn. Sau khi xác nhận, backend kiểm tra
lab, áp dụng kịch bản và gọi khôi phục sau 60 giây hoặc khi bấm **Khôi phục**.
Không tắt máy hay cưỡng bức dừng tiến trình khi đang gieo lỗi. Nếu khôi phục lỗi,
dashboard khóa lượt tiếp theo. Kiểm tra trạng thái bằng `bash lab/scripts/health_check.sh`
và khôi phục lab trước khi sử dụng tiếp.

### Chạy trong phiên systemd của người dùng

Nếu dùng Ubuntu có systemd và môi trường Python `.venv` ngay trong thư mục dự án,
có thể chạy dashboard ở nền bằng một trong các lệnh sau. Mỗi lần chuyển chế độ sẽ
khởi động lại dịch vụ. Đợi khôi phục xong trước khi chuyển và tải lại tab sau khi chuyển.

```bash
bash demo/live_service.sh readonly
bash demo/live_service.sh status
bash demo/live_service.sh control
bash demo/live_service.sh stop
```

Dịch vụ chỉ tồn tại trong phiên systemd của người dùng. Khi cần kết nối lại, kiểm tra
lab, khởi động lại chế độ chỉ đọc nếu dịch vụ đã dừng và mở lại tunnel trên Windows.
Trên máy chỉ triển khai code và frontend, chế độ Live và Mô phỏng hoạt động độc lập
với dataset. Replay cần có thêm dữ liệu dev tại máy chạy backend.

## Kiểm thử và phát triển

```powershell
.venv\Scripts\python.exe -m pytest -q tests/test_dashboard.py
npm.cmd --prefix demo/frontend run build
npm.cmd --prefix demo/frontend run test:ui
```

Bộ kiểm thử trình duyệt dùng Chrome đã cài, yêu cầu server mặc định đang chạy và tập
dev v3 đã giải nén. Có thể đặt `BROWSER_CHANNEL=msedge` hoặc `BASE_URL` nếu cần.
Ảnh chụp lưu cục bộ trong `results/dashboard/`. Khi phát triển, có thể bật
`npm.cmd --prefix demo/frontend run dev` ở terminal khác và dùng Vite tại cổng 5173.

### Kiểm thử Live qua tunnel 8081

Chạy `npm.cmd --prefix demo/frontend run test:live` khi dashboard ở chế độ
chỉ đọc. Chrome kiểm tra WebSocket, 11 thiết bị, 11 liên kết, 6 cặp OSPF Full,
eBGP, nhật ký và phản hồi HTTP 403 khi điều khiển bị khóa.

Chỉ khi lab dành riêng cho thử nghiệm, đã dừng datagen và đã bật `control`,
chạy `npm.cmd --prefix demo/frontend run test:live -- --faults`. Lệnh thay đổi
trạng thái lab thật. Chrome lần lượt kiểm tra 8 ca, bấm khôi phục cho 7 ca
và đợi bộ hẹn giờ 60 giây của ca ACL. Xem báo cáo trong
`results/dashboard/live-faults.json`. Sau khi chạy, chuyển về `readonly` và
xác minh bằng `bash lab/scripts/health_check.sh --wait 60` trên Ubuntu.
