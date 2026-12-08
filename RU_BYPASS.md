# Bypass IP Nga và .ru

Chạy bằng root trên **relay Ubuntu 24.04 amd64 đã dựng bằng repo này và đã Restore database LucX**. Cần có kernel inbound `xui-awg1`, subnet `10.8.0.0/24` và backhaul `awg32`. Không chạy trên exit.

Cài và bật bằng một lệnh:

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/dinhnhanmta/awg-relay-installer/main/install.sh) --ru-bypass
```

Cũng có thể chạy trực tiếp `bash <(curl -fsSL https://raw.githubusercontent.com/dinhnhanmta/awg-relay-installer/main/ru-bypass-all.sh)`.

Nếu relay dùng IP floating/NAT (WAN trong VPS là IP nội bộ), thêm `--relay-ip IP_CÔNG_KHAI` sau `--ru-bypass` để thiết lập đường vào panel đúng IP.

Lệnh cài kiểm tra tương thích trước khi thay đổi; tải các thành phần có SHA256 đã ghim, cài/nâng cấp tiện ích IP hiện có, cài mosdns v5.3.4 rồi bật dịch vụ. Đồng thời cố định panel tại `/`, cổng `2444`, và cho phép truy cập panel qua VPN. Nếu đã cài đúng bản `.ru` này, chạy lại sẽ giữ bản cài và bật lại; controller khác bản sẽ dừng để kiểm tra. Không hỏi mật khẩu gói khôi phục, không sửa thông tin khách. Kết thúc cần thấy `READY`.

Quản lý cả hai phần:

```bash
ru-bypass-all status
ru-bypass-all off
ru-bypass-all on
```

- `on`: bật IP Nga và `.ru` cho tất cả khách kernel AWG hiện tại và khách mới trong `10.8.0.0/24`; bật tự khởi động cùng máy.
- `off`: tắt dịch vụ `.ru`, trả DNS mới về cấu hình gốc rồi gỡ bypass IP Nga; lưu lượng mới về `awg32`. Đồng thời tắt tự khởi động dịch vụ.
- `status`: hiển thị trạng thái dịch vụ, chế độ IP và số IP học từ tên miền.

Sau khi bật/tắt, ngắt/kết nối lại VPN và đóng/mở lại ứng dụng. Bộ cài không xóa conntrack toàn máy: các phiên web/video và DNS cache cũ có thể giữ tuyến trước đó. Cấu hình khách, key, MTU/MSS và TLS giả giữ nguyên. Panel chỉ restart nếu phải đổi cổng/path; DB được sao lưu cục bộ trước khi đổi hai thiết lập đó. Xem [phần truy cập panel](README.md#sửa-truy-cập-panel-qua-vpn-trên-relay-đã-cài). Quyền truy cập panel giữ nguyên khi tắt bypass Nga. Dịch vụ được cấu hình tự khởi động sau reboot; hãy kiểm tra sau reboot trên cặp VPS mới trước khi bỏ máy cũ.

## Quy tắc chọn tuyến

1. IPv4 thuộc danh sách GeoIP Nga → WAN relay.
2. Tên miền `.ru` và tên miền con → DNS Yandex qua WAN relay; các IPv4 trả về được đưa vào nft set dạng `/32`, rồi policy routing/NAT đưa kết nối mới qua WAN relay. Quy tắc này áp dụng cả khi website `.ru` đặt máy chủ ngoài Nga.
3. Các đích khác → giữ tuyến `awg32` qua exit. DNS thường của khách được chuyển tới mosdns nội bộ; DNS ngoài `.ru` đi qua backhaul.

Không cần đưa toàn bộ HTTP/HTTPS qua proxy ứng dụng mới. mosdns chỉ xử lý DNS, lưu lượng web vẫn được Linux chuyển tiếp. Cổng DNS `15353` chỉ phục vụ nội bộ relay/VPN, không mở DNS công khai.

## Giới hạn

- IPv4 và kernel AWG `xui-awg1`; không áp dụng cho VLESS/REALITY, IPv6 hoặc tuyến AWG chuyển tiếp UDP trực tiếp tới exit.
- DNS mã hóa DoH/DoT trên thiết bị có thể tránh được việc nhận diện tên miền. Cần tắt DNS bảo mật nếu muốn áp dụng quy tắc `.ru` ổn định.
- Bộ định tuyến làm việc theo IP đã học: tên miền khác dùng chung IP CDN có thể cùng đi qua relay. Không giải mã HTTPS/SNI.
- Website chuyển hướng sang tên miền khác được xét lại theo đích mới. Ví dụ `2ip.ru` chuyển sang `2ip.io/ru/`: `.io` không thuộc `.ru`, nên trang cuối vẫn có thể hiện IP exit. Không có ngoại lệ riêng cho `2ip.io` trong bản này.
- Chưa có cập nhật GeoIP tự động; danh sách được ghim. Tự áp dụng cho khách mới không phải tự cập nhật danh sách.
- Khi không có upstream DNS hoạt động, dịch vụ không bật chuyển hướng DNS khách; nếu khởi động lỗi thì gỡ tài nguyên `.ru` của lần khởi động đó. Không tự chuyển DNS thế giới sang WAN relay.

## Tương thích phần IP cũ

Lệnh `ru-bypass on|off|status` và file `ru-bypass.sh` cũ được giữ nguyên cho quản lý **chỉ IP**. Dùng `ru-bypass-all` để bật/tắt cả hệ thống, tránh tắt phần IP trong khi DNS `.ru` còn hoạt động. Chỉ cài tiện ích IP cũ thì vẫn cần bật lại sau reboot; bản kết hợp dùng hook khởi động của dịch vụ `.ru` để bật cả IP.

Nếu chỉ muốn tắt `.ru` nhưng giữ bypass IP:

```bash
python3 /opt/awg-ru-domain/control.py disable
```

Các file `.ru` ở `/opt/awg-ru-domain/`, dịch vụ `awg-ru-domain.service`. Phần IP ở `/root/amnezia-relay-deploy/ru-bypass-all-v2/`, gồm bản chụp và hoàn tác các lần bật. `ru-bypass-all off` là cách hoàn tác chung.

Nguồn: [mosdns](https://github.com/IrineSistiana/mosdns) v5.3.4 và [Loyalsoldier/geoip](https://github.com/Loyalsoldier/geoip) `text/ru.txt` commit `eace600e4e2d6708de3948b047ff9ff7bc5b5b11`, SHA256 `779e867ddeec1aca1e9501cc8cfe45f9c5d77531512a36c58d51e949da49adde` (13069 dải IPv4). Bản domain adapter được kiểm tra bằng DNS UDP/TCP, nftables, policy routing, SNAT, khách mới, cache và hoàn tác trong namespace Linux. Bộ cài không chứa thông tin khách hoặc khóa.
