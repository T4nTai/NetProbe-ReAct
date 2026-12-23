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

Giải nén archive theo [README chính](../README.md). Dashboard ưu tiên
`data/v4/dev` và vẫn hỗ trợ v3 ở `data/dev`. Chỉ incident thuộc index dev được
chọn. Chọn **Replay**, phiên bản, incident và mức nhiễu N0, N1 hoặc N2. Chọn
một host để xem ping và traceroute đã lưu tới 3 host còn lại.

### Chẩn đoán và so sánh

Mở **Chẩn đoán**. H0 và E2 chạy cục bộ. Mỗi lượt chẩn đoán mới dùng
`run_incident`, một phiên riêng, tối đa 15 tool và trả về `PredictionRecord`.

- **Phát lại A2** dùng các lượt chính thức trong
  `results/a2_study_v4/full/dev/A2/<noise>/run<1–3>` và `freeze.json` ở gốc
  đợt [đánh giá A2](../docs/a2_study.md). Thư mục này nằm ngoài Git. Máy khác
  cần có các tệp kết quả tương ứng. Không cần API key để phát lại. Dashboard
  đối chiếu manifest, dự đoán, lịch sử tool và ID bằng chứng với Replay.
  Thời gian phát trên màn hình được rút gọn, thời gian xử lý và token là của
  phiên đã lưu. Dùng các nút tạm dừng, tốc độ và xem ngay kết quả.
- **Chạy A2** chỉ khả dụng trên v4 khi máy chủ có khóa. Lượt này gửi cảnh báo
  và kết quả tool đã lọc đến VietAPI, có tính phí. WebSocket chuyển các bước
  và số token về trình duyệt. Mỗi máy chủ chạy một phiên A2 mới tại một thời
  điểm. Dừng, đổi incident hoặc đổi nguồn sẽ ngăn các lượt gọi tiếp theo.
  Yêu cầu đã gửi có thể vẫn hoàn thành và bị tính phí.
- **So sánh 3 hệ thống** chạy H0 và E2 trên cùng incident và mức nhiễu, dùng
  kết quả VietAPI hiện có hoặc phát lại lượt A2 đã chọn. Nút này không phát
  sinh cuộc gọi API mới. Chọn một hàng để xem chi tiết và các giả thuyết đã loại.
- Chọn bước kiểm tra để tô xanh thiết bị hoặc các đoạn traceroute có dữ liệu
  hop. Ping chỉ đánh dấu hai đầu. Viền tím nét đứt đánh dấu thiết bị đã kiểm tra.
  Viền đỏ chỉ ứng viên đầu tiên khi có kết luận. Mở ID bằng chứng để xem
  phép đo. Khuyến nghị chỉ hiển thị, không được thực thi trên lab.

Để nhập khóa tạm thời trong cửa sổ PowerShell, dùng lệnh sau. Có thể đổi cổng
nếu một dashboard khác đang chạy.

```powershell
.venv\Scripts\python.exe -m demo.dashboard --port 8081 --ask-vietapi-key
```

Hoặc đặt `VIETAPI_API_KEY` trong môi trường máy chủ hoặc `.env` riêng. Không
đưa khóa vào frontend. Địa chỉ cố định là `https://api.vietapi.tech/v1`.
Model mặc định là `deepseek-v4.1-flash-1214`. Có thể đặt `VIETAPI_MODEL`.
Dashboard hiển thị số token đầu vào và đầu ra của A2. Để xem chi phí thực tế,
kiểm tra tài khoản của nhà cung cấp.

Khi dùng cổng đăng nhập nhóm qua HTTPS, thành viên chỉ nhập mật khẩu nhóm.
Mọi phiên hợp lệ dùng chung cấu hình A2 của máy chủ. Trình duyệt chỉ nhận tên
mô hình và trạng thái sẵn sàng. Mỗi lượt chạy A2 gửi dữ liệu đến mô hình bên
ngoài và dùng hạn mức chung. Đăng nhập và phát lại kết quả không gọi mô hình.
Nếu dùng `--ask-vietapi-key`, khóa chỉ tồn tại trong RAM của tiến trình.
Quản trị viên cần nạp lại sau khi khởi động lại tiến trình hoặc máy chủ.

Kiểm tra giao diện ngoại tuyến bằng `npm.cmd --prefix demo/frontend run test:ui`.
Để kiểm tra thêm một ca **có tính phí**, khởi động máy chủ có khóa, mở
PowerShell trong `demo/frontend`, đặt `$env:BASE_URL='http://127.0.0.1:8081/'`
rồi chạy `node tests/vietapi.mjs --live`. Các phép đo vẫn dùng dev v4 Replay.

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
lab và giữ lỗi cho đến khi bạn bấm **Khôi phục** ở góc trên bên phải. Nút này
dùng được cả trong trang **Chẩn đoán**. Live không có bộ đếm 60 giây. Dừng A2,
đóng tab hoặc tải lại trang không gỡ lỗi. Nếu lỗi còn hoạt động khi mở lại
dashboard, giao diện tự chọn Live. Nếu chuyển nguồn, chọn **Về Live** để khôi phục.
Đợi trạng thái **Đã khôi phục** trước khi gieo lỗi tiếp theo. Khi máy chủ dừng
bình thường, dashboard cũng yêu cầu khôi phục để tránh bỏ quên lỗi.
Không tắt máy hay cưỡng bức dừng tiến trình khi đang gieo lỗi. Nếu khôi phục lỗi,
dashboard khóa lượt tiếp theo. Kiểm tra trạng thái bằng `bash lab/scripts/health_check.sh`
và khôi phục lab trước khi sử dụng tiếp.

### A2 trên lab thật

Trong phiên SSH Ubuntu, dùng `.venv/bin/python -m demo.dashboard --live --ask-vietapi-key`.
Nhập khóa ẩn trên máy chủ. Nếu dịch vụ systemd đang chiếm cổng, đợi lab khôi phục
rồi dừng dịch vụ trước. Chỉ thêm `--enable-faults` khi cần thử lỗi có kiểm soát.
Mở **Live → Chẩn đoán** qua tunnel. Cả hai nút đều gửi cảnh báo và đầu ra tool
đã lọc tới VietAPI, có tính phí. Chế độ giám sát thông thường không gọi mô hình.

- **Live Snapshot** đo ping và traceroute trên 12 cặp host có hướng, đọc 6 nhóm
  trạng thái và nhật ký gần đây. Ảnh được giữ trong RAM. Đợi giao diện hiện giờ
  chụp rồi có thể khôi phục lab. Sơ đồ điều tra và bằng chứng vẫn thuộc ảnh đã chụp.
- **Live Direct** bắt đầu từ yêu cầu kiểm tra sức khỏe chung. A2 đọc tool thật
  từng bước. Sơ đồ điều tra ghi lại thời điểm bắt đầu, bằng chứng lấy từ lần gọi
  tool. Nếu cần xem trạng thái hiện tại, quay lại **Sơ đồ mạng**.
- Cả hai kiểm tra thay đổi phiên điều khiển và đối chiếu cổng, OSPF, BGP, tuyến
  và ACL ở hai đầu khoảng đo. Snapshot bỏ ảnh nếu lab thay đổi lúc thu thập.
  Direct bỏ kết luận khi trạng thái thay đổi trong phiên. Yêu cầu mô hình đang
  chạy có thể phải đợi phản hồi mới dừng. Thay đổi từ terminal khác rồi hoàn tác
  hoàn toàn giữa hai lần đo có thể không được phát hiện.
- Nhật ký chẩn đoán giới hạn ở 50 bản ghi gần nhất trong 3 phút. Một phiên
  dùng một `ToolSession` với tối đa 15 lượt. Đo giám sát và chuẩn bị ảnh diễn ra
  bên ngoài ngân sách này. Trường `N0` của bản ghi Live chỉ biểu thị không thêm
  nhiễu nhân tạo. Kết quả Live không thuộc benchmark hay split dataset nào.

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
.venv\Scripts\python.exe -m pytest -q tests/test_dashboard.py tests/test_investigation.py tests/test_live_diagnosis.py
npm.cmd --prefix demo/frontend run build
npm.cmd --prefix demo/frontend run test:ui
```

Bộ kiểm thử trình duyệt dùng Chrome đã cài, yêu cầu server mặc định đang chạy và tập
dev đã giải nén. Để kiểm tra đầy đủ, cần v3, v4 và các lượt phát lại A2 chính thức.
Có thể đặt `BROWSER_CHANNEL=msedge` hoặc `BASE_URL` nếu cần.
Ảnh chụp lưu cục bộ trong `results/dashboard/`. Khi phát triển, có thể bật
`npm.cmd --prefix demo/frontend run dev` ở terminal khác và dùng Vite tại cổng 5173.

### Kiểm thử Live qua tunnel 8081

Chạy `npm.cmd --prefix demo/frontend run test:live` khi dashboard ở chế độ
chỉ đọc. Chrome kiểm tra WebSocket, 11 thiết bị, 11 liên kết, 6 cặp OSPF Full,
eBGP, nhật ký và phản hồi HTTP 403 khi điều khiển bị khóa.

Chỉ khi lab dành riêng cho thử nghiệm, đã dừng datagen và đã bật `control`,
chạy `npm.cmd --prefix demo/frontend run test:live -- --faults`. Lệnh thay đổi
trạng thái lab thật. Chrome lần lượt kiểm tra và bấm khôi phục cả 8 ca.
Riêng ca ACL, Chrome tải lại trang và xác minh sau hơn 60 giây lỗi vẫn còn
trước khi bấm **Khôi phục**. Xem báo cáo trong
`results/dashboard/live-faults.json`. Sau khi chạy, chuyển về `readonly` và
xác minh bằng `bash lab/scripts/health_check.sh --wait 60` trên Ubuntu.

### Kiểm thử tích hợp A2 Live

Trên Ubuntu khi lab khỏe, chạy
`NETPROBE_LAB_TEST=1 .venv/bin/python -m pytest -q tests/test_live_diagnosis.py -k containerlab`.
Hai ca dùng A2, LangGraph, WebSocket và 10 tool với phép đo thật. Phản hồi mô
hình do `Preview` cung cấp. Không dùng các kết quả này để chấm độ chính xác.

Để kiểm tra giao diện với lỗi thật và mô hình mô phỏng, dừng service khi lab đã
khôi phục, chạy `.venv/bin/python -m tests.live_preview --enable-faults` trên Ubuntu.
Từ Windows tại `demo/frontend`, chạy `node tests/live-a2.mjs --faults`. Bài kiểm tra
đo Direct khi lab khỏe, chụp ACL chặn lưu lượng rồi khôi phục, sau đó khôi phục
giữa phiên Direct có sai cost OSPF để kiểm tra loại kết quả cũ.

Để thử với dịch vụ **có tính phí**, thay máy chủ kiểm thử bằng dashboard thật
với `--live --enable-faults --ask-vietapi-key` và thêm `--paid` vào lệnh Node.
Chỉ thực hiện khi được phép gửi telemetry. Kết thúc thử nghiệm, xác nhận lab khỏe
rồi chuyển dịch vụ về chỉ đọc.
