# Facebook Downloader

Ứng dụng Windows để lưu Reels và Photos mà bạn có quyền tải và thu thập tự động. GUI nhận một URL tab mỗi lượt. CLI nhận nhiều tab từ dòng lệnh hoặc file UTF-8. Cả hai tải tuần tự và dùng chung lịch sử nếu chọn cùng thư mục gốc và cùng định danh profile.

## Bản 1.3.0 · Tải tiếp Reel đang dở trên GUI

Mở **Unfinished Downloads → Resume** và đăng nhập lại khi Chromium yêu cầu. App lấy liên kết tải mới, kiểm tra phần đã lưu rồi yêu cầu máy chủ gửi phần còn thiếu. **Resumed at …%** cho biết vị trí tiếp tục của từng luồng. Video và âm thanh có thể có tiến độ khác nhau.

- App kiểm tra SHA-256 của phần đã lưu, định dạng, máy chủ, đường dẫn, ETag mạnh, kích thước và phạm vi byte trả về. Tham số chữ ký trong URL có thể thay đổi. Nếu máy chủ bỏ qua yêu cầu hoặc dữ liệu không khớp, app tải lại luồng đó từ đầu. App vẫn dừng hoặc báo lỗi theo quy tắc truy cập khi gặp 401, 403 hay 429.
- Tính năng áp dụng cho các luồng HTTP(S) trực tiếp có đủ thông tin xác minh. Luồng phân mảnh, luồng thiếu thông tin xác minh và ảnh đang tải dở sẽ bắt đầu lại. CLI giữ nguyên cách tải cũ.
- **Stop**, đóng app và **Later** giữ bộ nhớ tạm của tác vụ. Nếu tiến trình bị tắt đột ngột, app dùng mốc đã ghi an toàn gần nhất. Mở một lượt mới bằng **Start** sẽ tạo tác vụ riêng.
- App lưu bản tạm của từng luồng trong thư mục `reel-parts-<mã tác vụ>` cạnh `recovery.sqlite3`. Cần thêm dung lượng trên ổ chứa dữ liệu ứng dụng. App dọn bản tạm sau khi xác nhận lưu thành công hoặc khi bạn chọn **Discard Task**. Bộ nhớ tạm không lưu cookie, mật khẩu hay URL tải có chữ ký. Các file `.part` cũ trong thư mục `tmp...` không có thông tin đối chiếu nên app giữ nguyên và không dùng để ghép.

### Khôi phục tác vụ trên GUI từ bản 1.2.0

**Scan & Download** và **Resume** trên GUI lưu tác vụ trước khi mở Chromium. Khi bạn dừng, đóng app, mất kết nối hoặc gặp lỗi, lần mở tiếp theo sẽ hiển thị **Unfinished Downloads** nếu tác vụ còn lưu. **Scan Only** và CLI giữ cách hoạt động cũ.

1. Chọn đúng profile, tab và thư mục lưu. **Resume** mở lại tác vụ đó. Đăng nhập thủ công khi Chromium yêu cầu. Nếu đang có phiên đăng nhập hợp lệ, app dùng lại phiên đó.
2. **Later** đóng hộp thoại và giữ nguyên danh sách. Dùng nút **Unfinished** ở đầu cửa sổ để quay lại. Nếu muốn khôi phục đúng lô đã chọn, dùng nút này thay vì tạo lượt mới bằng **Start**.
3. **Discard Task** yêu cầu xác nhận trước khi bỏ tác vụ và bộ nhớ tạm riêng của nó. File đã tải và `history.sqlite3` vẫn được giữ nguyên.

Sau khi quét xong, app lưu danh sách ID theo thứ tự trước khi tải file đầu tiên. Nếu chọn 3 ID và 2 file còn hợp lệ, app chỉ tải ID còn thiếu. Số đã hoàn thành trong hộp thoại là số ghi nhận lần cuối. Khi tiếp tục, app kiểm tra lại từng file với lịch sử.

Nếu bị ngắt trước khi chốt danh sách ID, **Scan & Download** quét lại tab từ đầu theo Limit cũ, còn **Resume** đọc lại các mục chưa hoàn tất trong lịch sử. Thứ tự Facebook có thể thay đổi. Khi toàn bộ lô đã hoàn tất, mục khôi phục sẽ tự biến mất. Nếu ổ lưu trữ bị ngắt kết nối, hãy kết nối lại ổ trước khi Resume.

App lưu thông tin tác vụ trong `recovery.sqlite3` tại thư mục dữ liệu ứng dụng cục bộ của người dùng. Dữ liệu gồm URL tab chuẩn hóa, đường dẫn lưu, chế độ, Limit, thời điểm, danh sách ID và tiến độ. App không lưu mật khẩu, cookie hay URL tải tạm vào đây. Tác vụ trước bản 1.2.0 chưa có mục khôi phục. Tác vụ lưu bằng bản 1.2.0 vẫn giữ danh sách ID, nhưng chưa có bộ nhớ tạm theo byte. Để tải tiếp các mục cũ, chọn **Resume** trên màn hình chính với cùng URL tab và Save Location.

### Bản 1.1.4 · `refactor/desktop-scan-cleanup`

- Trình quét dùng lại kết quả phân tích tối đa 8.192 URL trong từng lượt quét. Mỗi lần cuộn vẫn kiểm tra lại quyền truy cập, tab và nội dung đang hiển thị.
- Mỗi ID có một dòng và một trạng thái hiện tại. GUI chỉ cập nhật ô tiến độ khi phần trăm thay đổi. Khi dừng, các dòng đang tải hoặc chờ thử lại chuyển sang Stopped.
- GUI và CLI dùng chung quy tắc kiểm tra URL. Nhập một URL tab cho mỗi đối số hoặc mỗi dòng trong file. CLI báo vị trí nếu một dòng chứa nhiều URL.
- Giữ nguyên cơ chế tải Reel và Photo của bản 1.1.3, cấu trúc thư mục, lịch sử SQLite và quy tắc Resume. Khi cập nhật, chọn lại đúng Save Location và URL tab cũ. Không cần di chuyển hoặc xóa dữ liệu.

### Bản 1.1.3 · `fix/download-integrity`

- Khi tải Photos, ứng dụng mở `photo.php?fbid=<ID>&type=3` và kiểm tra lại ID trên thanh địa chỉ trước và sau khi tải. Bạn vẫn nhập URL tab Photos như trước.
- Sửa lỗi `conflicting photo ID` khi dãy số trong tên file CDN khác `fbid`. Ứng dụng ưu tiên ID gắn trực tiếp với ảnh và liên kết Facebook. Tên file chỉ là dấu hiệu phụ. Nếu một ảnh phụ có ID khác, ứng dụng loại riêng ảnh đó rồi tiếp tục đối chiếu ảnh đang mở với thông tin trang.
- Nếu gặp lỗi ở bản 1.1.2, chọn lại đúng URL tab và **Save Location**, chạy **Resume** với **Limit = 3**. Mở các ảnh đã lưu để đối chiếu trước khi tiếp tục với **Limit = All**. Giữ nguyên lịch sử và thư mục Reels.

### Các chức năng từ bản 1.1.2

- Sửa lỗi `Cannot confirm photo viewer and ID` khi Facebook mở ảnh ở trang riêng. Ứng dụng đối chiếu ID trên trang, liên kết ảnh và tên file CDN khi có. Nếu thiếu ID trên ảnh, ứng dụng có thể nhận diện khung xem ảnh riêng hoặc đối chiếu đường dẫn ảnh với thông tin trang dù tham số chữ ký khác nhau.
- Ứng dụng vẫn kiểm tra lại sau khi tải. Nếu chưa xác nhận được ảnh, dòng Retry và báo cáo ghi thêm lý do trong ngoặc, chẳng hạn `page ID mismatch` (trang chuyển sang ID khác) hoặc `multiple matching photos` (có nhiều ảnh cùng khớp).
- Nếu đã quét Photos bằng bản 1.1.1, giữ URL tab và thư mục lưu cũ. Chọn **Resume** với **Limit = 2** để kiểm tra hai ảnh còn thiếu. Khi đã kiểm tra đúng nội dung ảnh, chuyển sang **Resume** với **Limit = All**.

### Các chức năng từ bản 1.1.1

- Trình quét đọc các nhóm con trong cùng thư viện Reels hoặc Photos. Khi hàng cuối vừa lọt vào màn hình, ứng dụng cuộn thêm để kích hoạt tải tiếp và theo dõi cả thanh tiến trình nằm ngay sau lưới. Nếu có dấu hiệu chuyển sang khối khác, ứng dụng chờ 12 lần kiểm tra ổn định theo mặc định. Thời gian chờ có thể bắt đầu lại khi có ID mới hoặc bố cục thay đổi.
- Nếu bản cũ dừng sớm, chọn **Scan & Download** với **Limit = All** tại đúng thư mục cũ. **Resume** chỉ biết các ID từng được ghi vào lịch sử. Hãy kiểm tra riêng các ảnh cũ nghi bị lưu nhầm vì việc đối chiếu file với lịch sử không xác nhận được nội dung ảnh.
- Khi tải ảnh, app ưu tiên ID khớp. Nếu thiếu ID trên ảnh, app kiểm tra thông tin trang và đường dẫn ảnh hoặc chờ một ảnh duy nhất ổn định trong hộp thoại. App kiểm tra lại sau khi nhận dữ liệu và báo lỗi nếu ảnh thay đổi hoặc không xác định được ảnh cần lưu.

### Các chức năng từ bản 1.1.0

- **Pause / Continue** tạm dừng và tiếp tục ở ranh giới bước quét, kiểm tra lịch sử hoặc file. **Stop** hủy công việc, giữ Chromium. Lượt tải hoặc xác minh đang chạy có thể cần kết thúc trước. **Log out** và thoát ứng dụng đóng phiên cục bộ.
- Khi gặp HTTP 429, yêu cầu xác minh hoặc ba lần tải Reel liên tiếp bị 403, chương trình dừng. Xem Chromium để kiểm tra tài khoản. Thiếu FFmpeg chỉ ảnh hưởng job cần video, có thể chuyển sang Photos hoặc Scan Only trên GUI.
- Chuyển hướng không xác minh được danh tính hoặc tab sẽ dừng quét nguồn đó. Nếu có nhiều ảnh không phân biệt được, app không chọn theo diện tích hiển thị. Kiểm tra URL và giao diện trang khi gặp lỗi xác nhận.
- Lịch sử cũ được bổ sung cột SHA-256 khi mở. File cũ chưa có mã đối chiếu vẫn được kiểm tra bằng dung lượng. File mới có mã SHA-256 và được đọc lại khi kiểm tra, có thể mất thời gian với thư viện lớn.
- File hỏng thuộc lịch sử được giữ trong `.backup-*` nếu phải thay thế tại cùng đường dẫn. File ngoài quản lý được giữ nguyên. Nếu lượt trước bị ngắt sau khi xuất file, Resume đối chiếu đường dẫn và SHA-256 với nhật ký ghi dở trước khi tải lại. Không xóa file, bản sao hoặc SQLite nếu gặp xung đột.
- CLI tách **ScanErrors** khỏi lỗi tải. Scan Only chỉ báo số ID phát hiện và lỗi quét. Một lượt tải thành công chỉ xác nhận danh sách đã chọn. `idle`, `grid-end` hoặc `stalled` không chứng minh đã lấy đủ mọi nội dung.

### Kiểm tra video tùy chọn

Nếu muốn giải mã toàn bộ video mới trước khi lưu, cài FFmpeg và chạy lệnh dưới trong PowerShell trước khi mở app. Có thể tốn thêm CPU và thời gian. Video không có tiếng vẫn hợp lệ. Chế độ này kiểm tra khả năng giải mã file đã nhận, không xác nhận được nguồn gốc hay âm thanh có bị thiếu từ phía máy chủ.

```powershell
$env:DOWNLOADER_VERIFY_VIDEO = "1"
```

Để trở về mặc định, mở cửa sổ PowerShell mới hoặc chạy `Remove-Item Env:DOWNLOADER_VERIFY_VIDEO`. Kiểm tra có giới hạn 10 phút mỗi file.

### Cách đọc thống kê

Mỗi ID trong lượt tải thuộc một nhóm khi kết thúc. **Selected = Saved + Skipped + Errors + Deferred + Unprocessed**. Files là số file thuộc các mục lưu thành công. Nhật ký JSON trong `local/runs` có thể chứa tên profile và mã nội dung. Không chia sẻ nguyên thư mục này. Giữ riêng `history.sqlite3`, bản dự phòng và media. Chạy từ thư mục dự án để các đường dẫn tương đối nhất quán.

## Chọn chế độ khi chạy lại

- **Scan & Download** quét lại tab để tìm cả nội dung mới. File còn khớp lịch sử sẽ được bỏ qua.
- **Resume** chỉ xử lý các mục còn thiếu trong lịch sử. Nếu dừng giữa lúc quét, hãy chọn **Scan & Download** để tìm tiếp.
- **Scan Only** xuất danh sách URL để đối chiếu. File này chứa URL từng media, không dùng làm danh sách tab đầu vào.

## Cài đặt lần đầu bằng PowerShell

Yêu cầu Python 3.11 trở lên. Chạy trong thư mục chứa các dự án.

```powershell
git clone --branch feature/partial-file-resume https://github.com/Lolakien/Facebook-Downloader.git
Set-Location Facebook-Downloader
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[gui]"
.\.venv\Scripts\python.exe -m playwright install chromium
Get-Command ffmpeg, ffprobe
```

Nếu chỉ dùng CLI, thay `".[gui]"` bằng `.` trong lệnh cài gói. Nếu thiếu FFmpeg, cài bằng `winget install --id Gyan.FFmpeg -e`, sau đó mở lại PowerShell trong thư mục dự án và kiểm tra lại hai lệnh. Chỉ tải ảnh hoặc quét URL thì không cần FFmpeg.

Để cập nhật bản đã clone, chạy `git fetch origin`, `git switch feature/partial-file-resume` rồi `git pull --ff-only origin feature/partial-file-resume`, sau đó chạy lại hai lệnh cài gói và Chromium.

## GUI cho Windows

Sau khi cài môi trường và Chromium như trên, mở PowerShell trong thư mục dự án rồi chạy

```powershell
.\.venv\Scripts\Activate.ps1
python -m facebook_downloader.gui
```

Khi môi trường ảo đang bật, chỉ cần chạy lệnh thứ hai. Có thể dùng `fb-gui` trong môi trường đã cài gói. CLI vẫn dùng được riêng.

1. Dán đúng một URL tab Reels hoặc Photos theo bảng bên dưới. Kiểm tra **Save Location** và **Folder Name**. Khi đã có dữ liệu, chọn lại thư mục gốc và dùng cùng kiểu URL (ID hoặc username) để khớp với lịch sử cũ. GUI giữ cấu trúc `Profile_<ID hoặc username>/Reels` và `Profile_<ID hoặc username>/Photos`.
2. Chọn chế độ và **Limit** (0 hiển thị All). **Scan Only** ghi danh sách TXT tại Save Location. **Scan & Download** quét rồi tải. **Resume** trên màn hình chính đọc các mục còn thiếu của tab từ SQLite. Để dùng lại phần Reel đã tải dở, chọn **Unfinished → Resume**. **Open Folder** mở nơi lưu kết quả của chế độ đang chọn.
3. **Start** sẽ mở Chromium khi chưa đăng nhập. Có thể bấm **Log in** trước. Đăng nhập thủ công và giữ Chromium mở. Các lượt chạy trong GUI dùng chung phiên tạm. **Stop** hủy tác vụ hiện tại và giữ Chromium mở. Nếu đang chờ đăng nhập, **Stop** hủy tác vụ đã xếp hàng. Khi tác vụ đã dừng, có thể chọn **Unfinished → Resume** trong cùng phiên. Công cụ có thể phải chờ phần tải nền hoặc ghi file hoàn tất. Tab làm việc tạm sẽ đóng khi tác vụ kết thúc. Chỉ **Log out** hoặc đóng ứng dụng mới chủ động đóng phiên Chromium cục bộ. Khi có cảnh báo truy cập, ứng dụng giữ cửa sổ để bạn kiểm tra và khóa **Start**. Hãy kiểm tra tài khoản và chỉ đăng nhập lại khi được phép.
4. Khi quét, ứng dụng hiển thị số ID đã thấy. Tiến độ tổng sau quét tính cả mục đã bỏ qua và mục lỗi. Tốc độ và phần trăm từng luồng Reel phụ thuộc vào dữ liệu yt-dlp cung cấp. Ảnh hiển thị trạng thái. Thumbnail lấy từ file cục bộ bằng FFmpeg khi hàng đó xuất hiện trên màn hình và tác vụ đã kết thúc hoặc dừng.
5. **Settings** lưu tùy chỉnh theo người dùng Windows. Ảnh nền được sao chép nguyên định dạng vào `%LOCALAPPDATA%\Facebook Downloader\background\wallpaper.img`. Solid Color giữ bản sao. Reset Default xóa bản sao. Ảnh thay thế chỉ được áp dụng sau khi đọc thành công.

## CLI — Tải nhiều profile trong một lần chạy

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
| `/profile.php?id=123456789&sk=reels_tab` hoặc `/example.name/reels/` | Chỉ Reels |
| `/profile.php?id=123456789&sk=photos` hoặc `/example.name/photos/` | Chỉ Photos |

Chỉ nhận hai loại tab trên. Để tải cả hai, nhập hai URL riêng. URL profile chung, Reel hoặc ảnh riêng lẻ, bài viết và album đều bị từ chối trước khi mở Chromium.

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
| Profile Reels | `downloads/Profile_<ID hoặc username>/Reels/` |
| Profile Photos | `downloads/Profile_<ID hoặc username>/Photos/` |

Lịch sử mỗi tab lưu ID, URL, tên, đường dẫn tương đối, chất lượng, kích thước, thời điểm tải UTC và trạng thái. Cùng ID ở hai profile được tải độc lập. Trong cùng tab, chương trình bỏ qua file đã hoàn thành nếu file còn tồn tại, đúng kích thước và khớp SHA-256 khi đã có mã. Khi tải thành công, `Selected = Saved + Skipped`.

Các thư mục Single cũ, `downloads/history.sqlite3` và `global_index.sqlite3` được giữ nguyên và không còn được sử dụng. Nếu media chỉ có ở Single, lượt tải từ profile sẽ lưu một bản riêng. Giữ nguyên các file `history.sqlite3` trong từng thư mục Profile. Không cần chuyển đổi lại.

Danh sách TXT do `--scan-only` xuất ra chứa URL từng media để đối chiếu. Để tiếp tục tải, dùng `--resume` với URL tab ban đầu hoặc file danh sách tab.

## Kiểm thử

### Kiểm thử offline

Sau khi cài gói GUI, Chromium và FFmpeg, chạy các lệnh sau. Bộ test dùng dữ liệu mô phỏng và ghi báo cáo JSON vào thư mục tạm riêng của từng bài kiểm thử. Kiểm tra cả số test bị bỏ qua nếu thiếu thư viện.

```powershell
$python = ".\.venv\Scripts\python.exe"
& $python -m unittest discover -v
& $python -m pip check
git diff --check
```

### Kiểm tra thủ công với Facebook

Các lệnh sau mở Chromium và tải tối đa ba mục mỗi tab. Chỉ chạy với nguồn bạn được phép sử dụng.

```powershell
$python = ".\.venv\Scripts\python.exe"
$reels = Read-Host "URL Reels Tab"
$photos = Read-Host "URL Photos Tab"
& $python -m facebook_downloader --limit 3 $reels $photos
```

Dán từng URL khi PowerShell hỏi. Hỗ trợ hai dạng tab `profile.php?id=...&sk=reels_tab` và `profile.php?id=...&sk=photos`. Khi gõ URL trực tiếp trong lệnh PowerShell, đặt URL trong dấu nháy để giữ ký tự `&`.

1. Mỗi lệnh truy cập Facebook mở một phiên Chromium tạm. Đăng nhập thủ công trực tiếp trong Chromium. Không nhập mật khẩu vào PowerShell.
2. Chương trình chờ tối đa 10 phút và tự chạy tiếp khi nhận diện đăng nhập thành công. Không cần nhấn Enter. Giữ Chromium mở cho đến khi lệnh kết thúc. Mọi URL trong cùng lệnh dùng chung phiên. Cả `--scan-only` và `--resume` đều truy cập Facebook.
3. Với hai tab có đủ dữ liệu, lần thử mới sẽ chọn 3 Reel và 3 ảnh. Kiểm tra kết quả `Selected=6 Saved=6 Skipped=0 Errors=0`, mở file và so sánh ID với URL. Nếu chạy lại, các file đã lưu được tính vào `Skipped`.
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

- Mỗi nguồn được quét rồi xử lý theo thứ tự nhập. GUI và CLI tải từng Reel hoặc từng ảnh một. Limit = All vẫn xử lý toàn bộ danh sách. Ảnh được mở từng trang rồi tải trực tiếp từ CDN theo phiên bản lớn nhất tìm được trong trình xem ảnh. Có thể chỉ định tên bằng `--name "Demo"` và thư mục bằng `--output "D:\Media"`.
- Tên file có dạng `Demo-1080p-123.mp4` hoặc `Demo-2048x1365-456.jpg`. Video lấy cạnh ngắn từ ffprobe. Ảnh lấy kích thước pixel từ Pillow. Khi thiếu tên, chương trình dùng tên dự phòng. Không ghi đè file đã có cùng tên.
- Chương trình đối chiếu file với lịch sử trước khi bỏ qua. Dùng Ctrl+C để dừng. `--resume` khởi động lại các mục chưa hoàn tất từ đầu file. Nếu bị ngắt lúc quét, chạy lại lệnh thường để tìm cả các mục chưa thấy.
- `limit` nghĩa là đã đủ số mục yêu cầu, tính cả mục đã tải. Khi dùng `--resume`, giới hạn chỉ tính các mục còn thiếu. `idle` nghĩa là nhiều lần không thấy ID mới và chưa xác định được điểm cuối. `stalled` nghĩa là trang không tiến triển. Hai trạng thái cuối đều không chứng minh đã lấy đủ. Chương trình chờ danh sách đầu trang ổn định khoảng một giây (tối đa khoảng ba giây chờ) trước khi chọn ID. Facebook vẫn có thể đổi thứ tự giữa các lần quét. Tab Photos có thể gồm ảnh được gắn thẻ và không tự duyệt từng album con.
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

Đối chiếu số ID duy nhất theo từng tab. Khi kết thúc bình thường, kiểm tra tổng `Saved` và `Skipped` bằng `Selected` và `Errors=0`. Số này chỉ bao gồm mục tìm thấy. Nếu quá trình quét bị ngắt hoặc báo `stalled`, chạy lại lệnh trên để tìm thêm ID. Nếu đã quét hết hai tab và chỉ cần tải các mục còn thiếu, dùng `python -m facebook_downloader --resume $reels $photos` với cùng thư mục đầu ra.

## Phạm vi quét Photos và Reels

Trình quét tìm lưới media theo cấu trúc trang và tiêu đề tiếng Việt hoặc tiếng Anh. Trạng thái `grid-end` trong log cho biết ứng dụng đã nhận diện tiêu đề của phần tiếp theo và lưới đã ổn định. GUI hiển thị **Next section visible, coverage uncertain**. Một liên kết nằm ngoài lưới chưa đủ để kết luận đã tới cuối thư viện. Cả GUI và CLI đều cảnh báo khi chưa xác nhận được đã quét đủ. Nếu giao diện khác hoặc không xác định được lưới, hãy kiểm tra bằng lệnh sau trước khi tải.

```powershell
python -m facebook_downloader --scan-only $photos $reels
```

So sánh số lượng từng tab và các URL cuối trong hai file TXT với Facebook. Sau khi cập nhật từ bản quét toàn trang, cần quét lại từng tab trước khi dùng `--resume`. Danh sách chờ cũ có thể chứa nội dung gợi ý nên được giữ riêng. Các file đã tải vẫn được kiểm tra để bỏ qua. Chương trình không xóa file đã tải nhầm.
