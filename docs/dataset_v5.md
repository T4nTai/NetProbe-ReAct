# Thiết kế dataset v5

## Kết quả thu thập và kiểm tra ngày 20/12/2026 (UTC)

Đã thu **117/117 ca** theo thiết kế đã duyệt. [Archive](../data/releases/b2_dataset_v5.zip)
chứa 5.035 file, chia thành hai thư mục `dev` và `test`. Chín ca smoke được lưu riêng.
Xem [manifest](../data/releases/b2_dataset_v5.manifest.json) và
[checksum](../data/releases/b2_dataset_v5.zip.sha256) để đối chiếu bản phát hành.

| Hạng mục | Kết quả |
| --- | --- |
| Smoke trước khi thu chính thức | 9/9 đạt, gồm ACL /32 và TCP/179 theo cặp IP |
| QA trên Ubuntu và sau khi giải nén trên Windows | Dev 36/36, test 81/81, 0 lỗi |
| Đối chiếu danh mục với nhãn và lệnh thực tế | 0 nhóm cấu hình trùng giữa hai tập, 117 ID và 117 seed riêng biệt |
| Cửa sổ cảnh báo và số sự kiện gốc | 180 giây mỗi ca, từ 0 đến 121 sự kiện trước khi thêm nhiễu |
| Nội dung log theo từng mức | 117 bộ khác nhau ở mỗi mức khi so tập đa hợp gồm thiết bị, nguồn và thông điệp, bỏ qua ID và thời gian |
| Replay trên dev | 36 ca × 3 mức × 10 tool, đạt 1.080/1.080 lượt gọi |

Lab thu trên Ubuntu EC2 dùng tên và mạng quản lý riêng. Cấu hình 11 thiết bị,
liên kết và cấu hình FRR giữ nguyên. ID image Docker khác v4 và được ghi trong
manifest. Ca cuối là mạng khỏe, log FRR đã được dọn trước khi đo và có 0 sự kiện.
Mạng đã phục hồi nhưng kiểm tra cuối yêu cầu file log có nội dung. Sau khi
khởi tạo lại riêng lab thu, cả 6 bước kiểm tra đều đạt. Không thu lại hay
sửa các incident. Đã dọn lab tạm sau khi xác minh archive.

QA kiểm tra nhãn riêng, tham số gieo lỗi, trạng thái trong snapshot, cảnh báo
theo probe, ID bằng chứng, các bộ đếm tích lũy đã loại và log lặp. Kết quả này
không loại trừ mọi tương quan gián tiếp. Thời gian thu phản ánh thứ tự chạy dev
trước test. Tránh dùng thời gian tuyệt đối làm đặc trưng dự đoán. Chưa chấm
benchmark trên v5.

## Quy mô và đơn vị đánh giá

Giữ [topology của đề tài](../lab/topology.clab.yml) gồm 6 router FRR (R1–R5 và ISP),
1 switch SW1, 4 host và 11 liên kết. Mục tiêu là đo khả năng chẩn đoán trên cấu hình
mới của cùng mạng. Chưa thể suy rộng kết quả sang mạng khác hoặc nhiều lỗi đồng thời.

| Nhóm | Dev | Test | Điều kiện tách giữa dev và test |
| --- | ---: | ---: | --- |
| Mất liên kết cục bộ | 4 | 9 | Tách cả liên kết vật lý, kể cả khi đảo đầu gieo lỗi |
| Mất liên kết phía xa | 4 | 9 | SW1 eth1 và eth3 ở dev, eth2 ở test |
| Sai cost OSPF | 4 | 9 | Tách cổng có hướng và giá trị cost |
| Lệch MTU OSPF | 4 | 9 | Tách cổng và giá trị MTU |
| Lệch timer OSPF | 4 | 9 | Tách cổng và cặp hello/dead, giữ tỉ lệ 1/4 |
| Sai cấu hình neighbor BGP | 4 | 9 | Tách chế độ shutdown và các ASN sai theo nhóm cấu hình |
| Chặn TCP/179 | 4 | 9 | Tách bộ ba chain, hành động và phạm vi địa chỉ |
| ACL chặn lưu lượng | 4 | 9 | Tách router và bộ ba mạng nguồn, mạng đích, giao thức |
| Mạng khỏe | 4 | 9 | Thu độc lập, cùng quy tắc tạo cảnh báo |
| **Tổng** | **36** | **81** | **117 lượt, chia 30,8% và 69,2%** |

Trong 104 lượt có lỗi, có 30 cấu hình khác nhau trên dev và 64 trên test.
Đếm theo thiết bị, cổng và tham số thực sự thay đổi lệnh. Kiểm thử đối chiếu
lệnh bằng đối tượng mô phỏng. Thay seed, ID, probe hoặc số thứ tự không tạo
cấu hình mới. Hai đầu của một liên kết có thể cùng nằm trong test và có lệnh khác nhau.

**Mười lượt đo lặp đều thuộc lỗi phía xa.** Dev đo hai lần trên mỗi cổng eth1 và eth3.
Test đo chín lần trên eth2. Chỉ có một SW1 nên biết loại lỗi này đã đủ đoán đúng
thiết bị. Khi báo cáo, nên ghi riêng độ chính xác đến cổng, số cấu hình phân biệt,
kết quả theo từng loại lỗi và kết quả trung bình theo cấu hình. Đánh giá 13 ca khỏe
qua tỉ lệ báo động giả. Tránh coi mọi lần đo lặp là mẫu độc lập.

## Đa dạng và tách cấu hình

- Hai nhóm BGP dùng cả R1 và ISP. Mỗi nhóm chia 2/2 ở dev. Test chia 5/4 cho
  neighbor và 4/5 cho TCP/179 theo thứ tự R1/ISP. Hai đầu có tổng số lượt bằng nhau.
  Khi so trùng, bỏ qua đầu gieo lỗi để tránh cho cùng cấu hình sang tập kia.
- Bản nháp có 7 ca test trùng nhóm cấu hình BGP đã dùng trong dev v3/v4, gồm
  2 ca shutdown, 1 ca ASN 65500 và 4 ca REJECT mọi địa chỉ. V5 giữ shutdown
  ở dev cùng ASN sai 65099. Test neighbor chỉ dùng 5 ASN sai mới, do đó điểm
  test không đo khả năng phát hiện shutdown.
- TCP/179 dùng cả cổng nguồn và đích. `any` áp dụng với mọi địa chỉ, `peer`
  khớp IP phía đối diện, `pair` khớp cả hai IP theo chiều INPUT hoặc OUTPUT.
  Các rule khác nhau có thể gây cùng triệu chứng trên một phiên eBGP duy nhất.
- ACL dùng R2/R5 ở dev và R1/R4/ISP ở test, có mạng /24, host /32 và giao thức
  `all` hoặc `icmp`. Kiểm tra tĩnh đối chiếu CIDR với host và đường đi dự kiến.
  Với OSPF cost, probe phải đi qua cổng theo chiều bị thay đổi khi mạng khỏe.
- Cách tách áp dụng **trong từng loại lỗi**. Các loại khác nhau vẫn có thể dùng
  chung thiết bị hoặc liên kết. OSPF có thể dùng hai đầu khác nhau của cùng đường truyền.
  Cấu hình khác nhau cũng có thể tạo telemetry tương tự nhau.

Có **21/81** ca test mà cặp loại lỗi và thiết bị chưa từng xuất hiện trong dev v5.
Nhóm này gồm 4 liên kết cục bộ, 4 cost, 2 MTU, 2 timer và 9 ACL. Đây là tập con
để phân tích sau dự đoán bằng `unseen_location_cases`. Không cộng thêm vào tổng,
không chuyển `scenario_key` cho hệ thống chẩn đoán.

## Ngăn rò rỉ và kiểm soát nhiễu

- ID ngẫu nhiên quyết định thứ tự thu thập. Index công khai chỉ có tên tập, số ca
  và danh sách ID. Nhãn, seed, khóa kịch bản và mã băm thuộc dữ liệu riêng của QA
  và evaluator. Các hệ thống chẩn đoán chỉ sử dụng cảnh báo chuẩn hóa và tool đọc.
- Cảnh báo phiên bản 2 dựa trên probe. Bộ sinh nhiễu phiên bản 4 dùng seed độc lập
  với nhãn. N0, N1 và N2 lần lượt có 200, 500 và 5.000 dòng. Giữ sự kiện đã thu
  cả ID lẫn nội dung qua các mức. Từ chối ca vượt 200 sự kiện gốc để tránh cắt bằng chứng.
  Ba mức dùng chung sự cố, tạo 351 lượt đánh giá mỗi hệ thống nếu chạy đủ hai tập.
- Chỉ tinh chỉnh trên dev. Khóa hệ thống và quy tắc chấm trước benchmark test.
  Phép kiểm tra lịch sử chỉ đọc nhãn dev v3 và v4, bỏ qua ca khỏe và so theo
  [nhóm cấu hình QA](../datagen/qa.py). Kết quả hiện tại là 0 trùng ở mỗi bản.
  Nó không bao quát các phiên Live, demo hoặc smoke cũ. Ví dụ, SW1 eth2 đã có
  trong kịch bản demo.

## Cách kiểm tra thiết kế ngoại tuyến

Chạy từ thư mục gốc với hai tập dev đã giải nén. Có thể bỏ đối số `--history-dev`
khi chỉ kiểm tra nội bộ danh mục v5.

```powershell
python -m datagen.qa --check-catalog --history-dev data/dev data/v4/dev
python -m pytest -q tests/test_v5_design.py tests/test_catalog_balance.py
```

Mã SHA-256 của thiết kế là
`84b09f2d8241536f0ef36875115c801ff851dd365b23ac9abc089c9c7c0b3875`.
Mã này bao gồm topology YAML, danh mục dev/test/smoke, phiên bản dataset,
phiên bản cảnh báo, phiên bản nhiễu và số dòng từng mức. Kiểm thử sẽ báo nếu
thiết kế thay đổi. Khi phát hành phải tính checksum riêng cho archive.

## Quy trình nghiệm thu

1. Chạy smoke riêng tại `data/tmp/smoke-v5` trên lab dành cho thu thập. Chọn
   một cấu hình dev mỗi nhóm, gồm TCP/179 khớp hai IP và ACL /32. Không dùng
   danh sách demo trên dashboard. Không nhập 9 lượt này vào tập chính thức.
2. Xác nhận đủ 9/9 ca đạt trước khi thu toàn bộ vào `data/v5`. Kiểm tra mạng khỏe
   trước mỗi ca, xác nhận tác động, đối chiếu rule và probe thực, khôi phục lab.
   Nếu khôi phục lỗi, loại ca và reset lab. Dừng nếu reset xong vẫn chưa khỏe.
3. Chỉ đưa ca đã qua QA vào index. Kiểm tra đủ 36/81, không trùng ID hoặc seed,
   khớp từng kịch bản và tham số, QA từng tập và kiểm tra tách tập đã lưu.
   Kiểm tra log lặp, dấu hiệu lộ nhãn qua cảnh báo, thời gian, ID, bộ đếm và
   snapshot trên dữ liệu thật trước khi công nhận bản phát hành.
4. Ghi phiên bản, mã thiết kế, số ca, mức nhiễu, môi trường chung và checksum
   archive trong manifest. Giữ riêng dữ liệu v3/v4. Không chạy benchmark test
   trong quá trình chuẩn bị dữ liệu.
