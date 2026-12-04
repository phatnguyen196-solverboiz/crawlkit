# crawlkit

Lõi crawl/scrape gọn nhẹ theo kiến trúc **adapter** — viết lõi một lần, mỗi ngách bài toán chỉ là một file cấu hình YAML (không cần viết code) hoặc một class Python nhỏ.

Mọi adapter tự động kế thừa:
- **Polite fetching**: tôn trọng `robots.txt`, rate-limit theo host, retry backoff + `Retry-After`, hỗ trợ proxy (`CRAWLKIT_PROXY`) và Playwright (`render: true`) cho trang động.
- **Raw-first**: lưu bản gốc nén gzip (`raw/`) kèm manifest → web đổi HTML hay sửa parser chỉ cần chạy `crawlkit reparse`, không phải crawl lại.
- **Lịch sử thay đổi (CDC / SCD2)**: phát hiện bản ghi `new`, `changed`, `unchanged`, `removed` (chỉ đánh dấu gỡ khi lượt chạy sạch hoàn toàn) và hỗ trợ `volatile_fields` (bỏ qua timestamp phụ khi so sánh thay đổi).
- **Truy vấn & xuất dữ liệu**: hỏi thẳng bằng SQL qua DuckDB (`<adapter>` bản mới nhất và `<adapter>_history` toàn bộ lịch sử) hoặc xuất Parquet.
- **Tự vận hành**: log từng lượt chạy, cảnh báo Telegram khi lỗi, workflow GitHub Actions lưu dữ liệu sang nhánh orphan `data` để `main` luôn sạch code.

```mermaid
flowchart LR
  S["Seeds / Pagination"] --> F["Fetcher (httpx / Playwright)<br/>robots.txt · rate-limit · retry"]
  F --> R["Raw Store (.bin.gz + manifest)"]
  R --> P["Adapter (YAML / Python)<br/>parse + Pydantic validate"]
  P --> D["Change Detector<br/>new · changed · removed"]
  D --> O["JSONL History + State"]
  O --> Q["DuckDB SQL / Parquet Export"]
```

---

## Cài đặt

```bash
# Cài trực tiếp từ GitHub (kèm DuckDB để query/export Parquet)
pip install "crawlkit[analytics] @ git+https://github.com/phatnguyen196-solverboiz/crawlkit"

# Nếu cần crawl trang render bằng JavaScript (Playwright)
pip install "crawlkit[browser] @ git+https://github.com/phatnguyen196-solverboiz/crawlkit"
playwright install chromium

# Hoặc phát triển cục bộ
git clone https://github.com/phatnguyen196-solverboiz/crawlkit
cd crawlkit
pip install -e ".[dev]"
```

Hoặc dùng Docker (mount thư mục project vào `/work`):

```bash
docker build -t crawlkit .
docker run --rm -v "$PWD:/work" crawlkit run
```

---

## Bắt đầu một ngách mới trong 3 phút

Bạn không cần sửa mã nguồn `crawlkit`. Tạo một thư mục project riêng cho ngách của bạn:

```bash
# 1. Khởi tạo project (tạo crawlkit.yaml, adapters/, .gitignore, GitHub Actions)
crawlkit init my-price-tracker --name phong_tro
cd my-price-tracker

# 2. Chỉnh adapters/phong_tro.yaml rồi chạy thử 1 trang (không lưu data)
#    Xem ngay bản ghi parse được + tỷ lệ trường bị rỗng để chỉnh selector
crawlkit try phong_tro

# 3. Chạy thật (tự động đọc danh sách `run:` trong crawlkit.yaml)
crawlkit run

# 4. Kiểm tra trạng thái, truy vấn SQL hoặc xuất Parquet
crawlkit status
crawlkit query "select * from phong_tro limit 10"
crawlkit export
```

Nếu cần logic phức tạp hơn YAML (gọi API nhiều bước, xử lý auth, tính toán riêng), tạo adapter Python:

```bash
crawlkit new my_api --py
```

---

## Viết adapter theo 2 cách

### Cách 1: Không cần code (`adapters/books.yaml`)

Hỗ trợ `html`, `json`, `xml`, phân trang (`pages: [1, 5]` hoặc `next:`), chuyển đổi kiểu dữ liệu (`str`, `int`, `float`, `bool`, `vnd` cho chuỗi giá tiền VNĐ kiểu `"3.500.000 đ"`), `regex`, `map`, `page_fields`, `volatile`.

```yaml
name: books
description: Book catalogue sandbox - prices, ratings, stock.
format: html
seeds:
  - https://books.toscrape.com/catalogue/page-1.html
max_pages: 3
min_delay: 1.0
items: article.product_pod
key: [url]
fields:
  title:    {css: "h3 a", attr: title, required: true}
  url:      {css: "h3 a", attr: href, absolute: true, required: true}
  price:    {css: p.price_color, type: float}
  rating:   {css: p.star-rating, attr: class, regex: 'star-rating (\w+)', type: int,
             map: {One: 1, Two: 2, Three: 3, Four: 4, Five: 5}}
  in_stock: {css: p.availability, type: bool, regex: 'In stock', default: false}
next: {css: "li.next a", attr: href}
```

### Cách 2: Python (`adapters/my_niche.py`)

```python
from pydantic import BaseModel
from crawlkit import Adapter, RawResponse


class Item(BaseModel):
    id: str
    title: str
    price: int | None = None


class MyNiche(Adapter):
    name = "my_niche"
    schema = Item
    min_delay = 2.0
    track_removals = True  # đánh dấu `removed` nếu key biến mất ở lượt chạy sạch

    def seeds(self):
        return ["https://example.com/api/items?page=1"]

    def parse(self, raw: RawResponse):
        return [Item(**x) for x in raw.json()["items"]]

    def key(self, record: Item) -> str:
        return record.id


ADAPTER = MyNiche
```

---

## Các adapter có sẵn

Chạy `crawlkit list` để xem toàn bộ adapter (ưu tiên `CRAWLKIT_ADAPTERS` → `adapters/` trong project → adapter đóng gói sẵn):

| Adapter | Loại | Nguồn | Mục đích mẫu |
|---|---|---|---|
| `vcb_fx` | YAML (XML) | Vietcombank XML feed | Theo dõi lịch sử biến động tỷ giá (có `volatile: true` cho `as_of`) |
| `books` | YAML (HTML) | `books.toscrape.com` | Demo bóc tách HTML, regex/map, phân trang qua `next` |
| `weather` | Python (JSON) | Open-Meteo API | Dữ liệu thời tiết theo giờ (3 thành phố VN), theo dõi chỉnh sửa dự báo |
| `rss_news` | Python (XML) | VnExpress, Tuổi Trẻ | Tin tức mới và theo dõi sửa đổi tiêu đề/tóm tắt |

---

## Các lệnh CLI chính

| Lệnh | Tác dụng |
|---|---|
| `crawlkit init [dir] --name <niche>` | Dựng khung project mới kèm `crawlkit.yaml` và workflow GitHub Actions |
| `crawlkit new <name> [--py]` | Tạo thêm adapter YAML (mặc định) hoặc Python trong `adapters/` |
| `crawlkit list` | Liệt kê tất cả adapter khả dụng |
| `crawlkit try <name> [--url \| --file]` | Dry-run 1 trang: in bản ghi mẫu + bảng tỷ lệ trường bị rỗng để chỉnh selector |
| `crawlkit run [names...] [--all] [--no-raw] [--resume]` | Chạy crawl và lưu thay đổi (`--resume` tiếp tục từ checkpoint nếu lượt trước bị ngắt) |
| `crawlkit reparse <name> [--dt YYYY-MM-DD]` | Parse lại từ bản gốc `data/raw/` ra `data/reparsed/` không đụng state live |
| `crawlkit status [--last N]` | Xem lịch sử các lần chạy gần nhất |
| `crawlkit query "<SQL>" [--csv out.csv]` | Truy vấn DuckDB trên view `<adapter>` và `<adapter>_history` |
| `crawlkit export [--out dir]` | Xuất tất cả bảng mới nhất + lịch sử ra Parquet |

---

## Cấu trúc dữ liệu sinh ra (`data/`)

| Đường dẫn | Nội dung |
|---|---|
| `raw/<adapter>/dt=YYYY-MM-DD/<sha1>.bin.gz` | Bản gốc nén gzip để `reparse` bất cứ lúc nào |
| `raw/<adapter>/manifest.jsonl` | Mapping `hash → url, fetched_at, status` |
| `records/<adapter>/dt=YYYY-MM-DD/*.jsonl` | Chỉ ghi bản ghi `new`, `changed` (kèm `_changes` diff từng trường), `removed` |
| `state/<adapter>.json` | Trạng thái gần nhất của từng key (`hash`, `first_seen`, `last_seen`, `body`) |
| `state/<adapter>.http.json` | Cache `ETag` / `Last-Modified` phục vụ conditional GET (HTTP 304) |
| `state/<adapter>.checkpoint.json` | Ảnh chụp tiến độ tạm khi chạy với `--resume` (tự xoá sau khi commit) |
| `runs/<adapter>.jsonl` | Log thống kê, thời gian chạy và lỗi của từng lượt |
| `quarantine/<adapter>/dt=YYYY-MM-DD/*.jsonl` | Bản ghi parse được nhưng sai schema (kèm URL và lý do) để xem và xử lý sau, không bị bỏ im lặng |
| `export/*.parquet` | File Parquet xuất từ `crawlkit export` |

---

## Chạy tự động dài hạn (GitHub Actions)

Workflow mẫu tại [`.github/workflows/crawl.yml`](.github/workflows/crawl.yml) chạy hằng ngày lúc 08:00 giờ VN:
- Dữ liệu (`records/`, `state/`, `runs/`) được commit vào nhánh orphan **`data`** để lịch sử luôn được giữ giữa các lần chạy mà không làm rác nhánh `main`.
- Thêm secrets `TELEGRAM_BOT_TOKEN` và `TELEGRAM_CHAT_ID` trong phần Settings của repo để nhận thông báo Telegram ngay khi một adapter gặp lỗi.

## Độ bền, hiệu năng & bảo mật

- **Ghi nguyên tử & checkpoint/resume**: bản ghi và state chỉ được ghi khi commit cuối lượt chạy (crash giữa chừng không gây trùng lịch sử). Dùng `--resume` để tự lưu checkpoint mỗi 25 trang và chạy tiếp nếu tiến trình bị ngắt.
- **Diff theo từng trường**: bản ghi `changed` tự động đính kèm `_changes: {field: {"old": ..., "new": ...}}` (bỏ qua `volatile_fields`; có thể tắt bằng `track_diff = False`).
- **Cảnh báo lượt chạy suy giảm**: ngoài lỗi parse, lượt chạy bị coi là không ổn (`ok=false`, gửi Telegram) khi tỷ lệ fetch lỗi hoặc bản ghi sai schema vượt `max_error_ratio` (mặc định 20%), hoặc số bản ghi tụt dưới `min_volume_ratio` (mặc định 50%) so với lượt trước.
- **Fetcher tối ưu & an toàn**: hỗ trợ conditional GET (`ETag`/`Last-Modified` → 304), `Crawl-delay` trong `robots.txt`, `Retry-After` dạng ngày giờ HTTP, chạy song song nhiều worker (`concurrency`) vẫn giữ rate-limit riêng theo host, giới hạn kích thước response (`CRAWLKIT_MAX_BYTES`), và chặn SSRF tới IP nội bộ (đặt `CRAWLKIT_ALLOW_PRIVATE=1` khi test local).
- **Plugin adapter**: hỗ trợ nạp adapter từ gói `pip` ngoài qua entry-point group `crawlkit.adapters`.

## Triển khai lên Apify Store

Repo đã kèm sẵn cấu trúc Actor tại [`.actor/`](.actor/) và wrapper [`crawlkit/apify_actor/`](crawlkit/apify_actor/):
- Lưu lịch sử theo `monitorId` trong named Key-Value Store, đồng bộ checkpoint khi bị migrate, tính phí theo sự kiện (`result`), hỗ trợ Apify Proxy và chặn SSRF.
- Cài thêm extra: `pip install "crawlkit[apify]"`, kiểm thử bằng `apify run --purge`, sau đó đẩy lên bằng `apify push`.

## Đạo đức & nguyên tắc sử dụng
- Mặc định tôn trọng `robots.txt`, có độ trễ tối thiểu theo từng host (`min_delay`) và khai báo rõ `User-Agent`.
- Ưu tiên API công khai / RSS / XML trước khi dùng trình duyệt headless.
- Không thu thập thông tin định danh cá nhân (SĐT, email, địa chỉ cụ thể); chỉ công khai dữ liệu tổng hợp hoặc đã ẩn danh.

## Phát triển & kiểm thử

```bash
ruff check .
pytest -q
```
