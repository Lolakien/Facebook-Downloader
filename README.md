# Facebook Downloader

Bản CLI thử nghiệm cho Windows, dùng với nội dung bạn được phép tải và khi có quyền thu thập tự động. Không có GUI. Các bài kiểm thử tự động dùng dữ liệu mô phỏng và video cục bộ. Cần xác minh lại trên Facebook với tài khoản của bạn.

## Cài đặt lần đầu bằng PowerShell

Yêu cầu Python 3.11 trở lên. Chạy trong thư mục chứa các dự án.

```powershell
git clone https://github.com/Lolakien/Facebook-Downloader.git
Set-Location Facebook-Downloader
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m playwright install chromium
Get-Command ffmpeg, ffprobe
```

Nếu thiếu FFmpeg, cài bằng `winget install --id Gyan.FFmpeg -e`, sau đó mở lại PowerShell trong thư mục dự án và kiểm tra lại hai lệnh. Chỉ tải ảnh hoặc quét URL thì không cần FFmpeg.

Để cập nhật bản đã clone, chạy `git pull --ff-only origin main` trên nhánh `main`, sau đó chạy lại hai lệnh cài gói và Chromium.

## Tải nhiều profile trong một lần chạy

Chương trình dùng chung phiên Chromium cho các nguồn, xử lý từng tab theo thứ tự nhập. Trong thư mục dự án, tạo danh sách riêng một lần bằng PowerShell.

```powershell
New-Item -ItemType Directory -Force .\local | Out-Null
if (!(Test-Path .\local\profiles.txt)) {
    Copy-Item .\profiles.example.txt .\local\profiles.txt
}
notepad .\local\profiles.txt
```

Lưu file UTF-8, mỗi dòng một URL. Dòng trống và dòng bắt đầu bằng `#` được bỏ qua. Thư mục `local` đã được Git bỏ qua. Chọn đúng dạng URL theo nhu cầu.

| Dạng đường dẫn sau https://www.facebook.com | Phạm vi |
|---|---|
| `/profile.php?id=123456789` | Reels rồi Photos của profile này |
| `/profile.php?id=123456789&sk=reels_tab` hoặc `/example.name/reels/` | Chỉ Reels |
| `/profile.php?id=123456789&sk=photos` hoặc `/example.name/photos/` | Chỉ Photos |
| `/reel/123` hoặc `/photo.php?fbid=123` | Một media |

Khi kết hợp URL trực tiếp và file, các URL trực tiếp được xử lý trước. Nguồn trùng sau chuẩn hóa chỉ chạy một lần. Nên dùng cùng một kiểu định danh cho mỗi profile vì tên người dùng và ID số có thể trỏ tới cùng tài khoản. Nếu URL không hợp lệ, sửa dòng được báo trước khi bắt đầu.

```powershell
# Kiểm tra tối đa 3 ID mỗi tab, chưa tải media
python -m facebook_downloader --input .\local\profiles.txt --scan-only --limit 3

# Quét lại toàn bộ danh sách và tải mục còn thiếu
python -m facebook_downloader --input .\local\profiles.txt

# Chỉ tải mục còn thiếu đã biết, không quét thêm
python -m facebook_downloader --input .\local\profiles.txt --resume
```

Mỗi tab có số thứ tự, định danh nguồn và kết quả riêng. Lỗi quét cục bộ hoặc thiếu lịch sử của một nguồn khi dùng `--resume` được báo rồi chuyển sang nguồn tiếp theo. Nếu bị ngắt khi chưa quét hết danh sách, chạy lại lệnh thường. Yêu cầu đăng nhập, xác minh hoặc giới hạn truy cập có thể dừng cả phiên.

## Lưu trữ và chống trùng

Mỗi thư mục dưới đây có một file `history.sqlite3` riêng. File TXT của `--scan-only` vẫn nằm ở thư mục đầu ra chính.

| Nguồn | Thư mục mặc định |
|---|---|
| Single Reel | `downloads/Reels/` |
| Single Photo | `downloads/Photos/` |
| Profile Reels | `downloads/Profile_<ID hoặc username>/Reels/` |
| Profile Photos | `downloads/Profile_<ID hoặc username>/Photos/` |

Mỗi lịch sử lưu loại media, ID, URL Facebook chuẩn, tên, đường dẫn tương đối từ thư mục đầu ra, chất lượng, số byte, thời điểm tải UTC và trạng thái. `global_index.sqlite3` ở thư mục gốc tra cứu các vị trí theo loại media, ID và profile. Mỗi thư mục `--output` là một thư viện độc lập. Không so sánh nội dung hoặc tính hash.

| Đã có file đúng kích thước | Yêu cầu mới với cùng loại và ID | Xử lý |
|---|---|---|
| Single | Single | Bỏ qua |
| Single | Profile A | Chuyển sang Profile A và đổi tên theo tên profile hoặc `--name`, giữ nguyên chất lượng, phần mở rộng và thời điểm tải |
| Profile A | Single hoặc Profile A | Bỏ qua |
| Profile A | Profile B | Tải thêm bản độc lập vào Profile B |

Sau khi chuyển, lịch sử Single ghi `Moved` kèm đường dẫn mới, còn Profile ghi `Completed`. Nếu file đích đã tồn tại mà không xác minh được qua lịch sử, ứng dụng báo lỗi và giữ nguyên cả hai file. Nếu bị ngắt giữa lúc chuyển và ghi lịch sử, hãy mở lại ứng dụng với cùng thư mục đầu ra để hoàn tất bước ghi nhận. Giữ cả chỉ mục và lịch sử cục bộ. Khi thiếu chỉ mục, ứng dụng dựng lại từ các bản ghi đã hoàn thành.

`--scan-only` chỉ ghi danh sách và lịch sử quét. `--resume` xử lý các mục còn thiếu của từng nguồn, bao gồm việc chuyển từ Single nếu có sẵn. Trong một lượt tải không lỗi, `Selected = Saved + Moved + Skipped`. Mỗi lần chọn một mục từ một nguồn được tính riêng, kể cả khi cùng một ID được chọn ở nhiều nguồn.

### Cập nhật từ phiên bản dùng lịch sử chung

Khi khởi tạo chỉ mục, ứng dụng đọc `downloads/history.sqlite3` cũ và giữ nguyên file này. File đã nằm trong thư mục Profile được gán theo đường dẫn. File cũ ở thư mục gốc có một nguồn xác định được ghi nhận tại vị trí cũ, có thể chuyển từ Single khi sau này tải Profile. Nếu không xác định được nguồn duy nhất, ứng dụng cảnh báo và giữ nguyên file gốc. Lần tải sau có thể tạo thêm bản mới. Thời điểm tải của file cũ được ước tính từ thời điểm sửa file.

### Sắp xếp thư mục tải cũ một lần

Sau khi đóng mọi phiên Downloader đang chạy, tại thư mục dự án dùng:

```powershell
# Xem trước, không thay đổi file hoặc SQLite
python -m facebook_downloader.migrate --output downloads

# Di chuyển media ở thư mục gốc theo lịch sử và xác minh lại
python -m facebook_downloader.migrate --output downloads --apply
```

Nếu dùng thư mục tải khác, thay `downloads` bằng đúng đường dẫn hiện tại. Không cần mở Facebook hoặc tải lại media. File đã nằm đúng thư mục được giữ nguyên. Media ở gốc có một nguồn xác định được chuyển vào Reels, Photos hoặc thư mục Profile tương ứng, giữ nguyên tên và chất lượng. Các file SQLite, TXT, file lạ và thư mục khác được giữ lại. Lịch sử gốc được giữ để đối chiếu.

`Planned` là số file có thể chuyển, `Held` là số file media ở gốc chưa đủ thông tin, sai dung lượng hoặc bị trùng tên tại đích. `Moved` và `Verified` là số file đã chuyển và kiểm tra lại đường dẫn, lịch sử và dung lượng. Nếu `Held>0`, đọc các dòng KEEP để xử lý riêng. Lệnh trả mã 1 nếu còn file Held. Chương trình không suy đoán chủ sở hữu từ tên file. Nếu bị ngắt, chạy lại `--apply`; nhật ký di chuyển giúp hoàn tất cập nhật dang dở. Kiểm tra lại bằng lệnh xem trước, thông thường mong đợi Planned=0 Held=0. Không xóa lịch sử gốc cho đến khi xác nhận hoàn tất.

Danh sách chờ từ bản quét toàn trang chưa lọc gợi ý không được tự động tiếp tục. Hãy quét lại các tab đó. Tránh chạy song song các phiên bản dùng hai kiểu lịch sử khác nhau trên cùng thư mục.

## Kiểm thử

```powershell
$python = ".\.venv\Scripts\python.exe"
& $python -m unittest discover -v
$reels = Read-Host "URL Reels Tab"
$photos = Read-Host "URL Photos Tab"
& $python -m facebook_downloader --limit 3 $reels $photos
```

Dán từng URL khi PowerShell hỏi. Hỗ trợ hai dạng tab `profile.php?id=...&sk=reels_tab` và `profile.php?id=...&sk=photos`. Có thể thay bằng một URL đơn dạng `/reel/ID` hoặc `/photo.php?fbid=ID`. Khi gõ URL trực tiếp trong lệnh PowerShell, đặt URL trong dấu nháy để giữ ký tự `&`.

1. Mỗi lệnh truy cập Facebook mở một phiên Chromium tạm. Đăng nhập thủ công trực tiếp trong Chromium. Không nhập mật khẩu vào PowerShell.
2. Chương trình chờ tối đa 10 phút và tự chạy tiếp khi nhận diện đăng nhập thành công. Không cần nhấn Enter. Giữ Chromium mở cho đến khi lệnh kết thúc. Mọi URL trong cùng lệnh dùng chung phiên. Cả `--scan-only` và `--resume` đều truy cập Facebook. Công cụ migration chạy cục bộ.
3. Với hai tab có đủ dữ liệu, lần thử mới sẽ chọn 3 Reel và 3 ảnh. Kiểm tra kết quả `Selected=6 Saved=6 Moved=0 Skipped=0 Errors=0`, mở file và so sánh ID với URL. Nếu chạy lại, các file đã lưu được tính vào `Skipped`.
4. Kiểm tra đúng người đăng, âm thanh nếu video có tiếng, chất lượng và ID. Nếu có lỗi, chia sẻ mã lỗi và số đếm đã ẩn thông tin riêng tư. Đừng gửi cookie, mã đăng nhập, CSDL, URL ảnh tạm hay dữ liệu cá nhân vào issue công khai.

## Quét và tải hàng loạt

Mỗi dòng bên dưới là một lệnh độc lập. Chọn lệnh phù hợp.

```powershell
# Chỉ thu thập và xuất URL theo từng tab vào downloads
& $python -m facebook_downloader --scan-only $reels $photos

# Tải những mục còn thiếu từ danh sách đã lưu, không quét lại
& $python -m facebook_downloader --resume $reels $photos

# Quét lại và tải tất cả các mục tìm thấy, bỏ qua file đã hoàn tất
& $python -m facebook_downloader $reels $photos
```

- Mỗi nguồn được quét rồi xử lý theo thứ tự nhập. Tối đa 3 Reel đồng thời. Ảnh được mở từng trang rồi tải trực tiếp từ CDN theo phiên bản lớn nhất tìm được trong trình xem ảnh. Có thể chỉ định tên bằng `--name "Demo"` và thư mục bằng `--output "D:\Media"`.
- Tên file có dạng `Demo-1080p-123.mp4` hoặc `Demo-2048x1365-456.jpg`. Video lấy cạnh ngắn từ ffprobe. Ảnh lấy kích thước pixel từ Pillow. Khi thiếu tên, chương trình dùng tên dự phòng. Không ghi đè file đã có cùng tên.
- Chương trình kiểm tra sự tồn tại và kích thước file trước khi bỏ qua. Dùng Ctrl+C để dừng. `--resume` khởi động lại các mục chưa hoàn tất từ đầu file. Nếu bị ngắt lúc quét, chạy lại lệnh thường để tìm cả các mục chưa thấy.
- `limit` nghĩa là đã đủ số mục yêu cầu, tính cả mục đã tải. Khi dùng `--resume`, giới hạn chỉ tính các mục còn thiếu. `idle` nghĩa là đã tới cuối trang và nhiều lần không thấy ID mới. `stalled` nghĩa là trang không tiến triển. Hai trạng thái cuối đều không chứng minh đã lấy đủ. Chương trình chờ danh sách đầu trang ổn định khoảng một giây (tối đa khoảng ba giây chờ) trước khi chọn ID. Facebook vẫn có thể đổi thứ tự giữa các lần quét. Tab Photos có thể gồm ảnh được gắn thẻ và không tự duyệt từng album con.
- Khi hết phiên hoặc gặp giới hạn truy cập, kiểm tra tài khoản trong Facebook và chỉ chạy lại khi được phép. Chương trình không tự giải xác minh. Nếu không lấy được ảnh hoặc Reel, giao diện Facebook, quyền truy cập hoặc khả năng tương thích của yt-dlp có thể là nguyên nhân.
- Với cả Reels và Photos, trình quét giữ khoảng chờ 1 giây sau khi cuộn. Khi thấy ID mới hoặc lưới vừa hết trạng thái đang tải, trình quét chờ thêm 1 giây và kiểm tra lại trước khi cuộn tiếp. Nếu đã đạt `--limit`, trình quét trả kết quả ngay. Khoảng chờ này không thay đổi tốc độ tải file và không bảo đảm tránh được giới hạn tài khoản.
- Khi lệnh kết thúc, app đóng phiên tạm và trình duyệt. Lần sau app không dùng lại cookie hoặc bộ nhớ trang của phiên đó. Hồ sơ cũ ở `%LOCALAPPDATA%\FacebookDownloader\Chromium` được giữ nguyên và không còn được dùng. Đóng trình duyệt không đảm bảo thu hồi phiên phía Facebook. yt-dlp vẫn nhận thông tin phiên trong bộ nhớ khi tải Reel. Không chia sẻ thư mục hồ sơ hoặc dữ liệu riêng tư.

Mã thoát `0` khi hoàn thành không có lỗi được phát hiện, `1` khi có mục lỗi hay quét bị đình trệ, `2` khi sai tham số hoặc phải dừng và `130` khi người dùng ngắt.

## Auto Retry và kiểm thử toàn bộ tab

Mỗi mục gặp lỗi tạm thời (chưa xác nhận được ảnh và ID, timeout mạng, một số lỗi máy chủ) được thử lại tối đa 3 lần sau khi chờ ít nhất 2, 5 và 10 giây. Trong lúc chờ, hàng đợi vẫn xử lý các mục khác. Dòng `Retry` cho biết lần thử tiếp theo. Chỉ lỗi cuối cùng mới tính vào `Errors`. Khi gặp giới hạn 429 hoặc yêu cầu xác minh, chương trình dừng. Kiểm tra quyền truy cập trước khi tiếp tục.

Trong PowerShell với môi trường ảo đang bật và hai biến URL đã khai báo, bỏ `--limit` để quét và tải lần lượt toàn bộ hai tab.

```powershell
python -m facebook_downloader $reels $photos
```

Đối chiếu số ID duy nhất theo từng tab. Khi kết thúc bình thường, kiểm tra tổng `Saved`, `Moved` và `Skipped` bằng `Selected` và `Errors=0`. Số này chỉ bao gồm mục tìm thấy. Nếu quá trình quét bị ngắt hoặc báo `stalled`, chạy lại lệnh trên để tìm thêm ID. Nếu đã quét hết hai tab và chỉ cần tải các mục còn thiếu, dùng `python -m facebook_downloader --resume $reels $photos` với cùng thư mục đầu ra.

## Phạm vi quét Photos và Reels

Trình quét tìm lưới media theo cấu trúc trang và tiêu đề tiếng Việt hoặc tiếng Anh. Khi phát hiện khối khác ở dưới, ứng dụng chờ lưới ngừng bổ sung ID trước khi báo `grid-end`. Mốc này không đảm bảo đã lấy đủ. Nếu giao diện khác hoặc không xác định được lưới, hãy kiểm tra bằng lệnh sau trước khi tải.

```powershell
python -m facebook_downloader --scan-only $photos $reels
```

So sánh số lượng từng tab và các URL cuối trong hai file TXT với Facebook. Sau khi cập nhật từ bản quét toàn trang, cần quét lại từng tab trước khi dùng `--resume`. Danh sách chờ cũ có thể chứa nội dung gợi ý nên được giữ riêng. Các file đã tải vẫn được kiểm tra để bỏ qua. Chương trình không xóa file đã tải nhầm.
