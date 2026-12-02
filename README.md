# crawlkit

Lõi crawl nhỏ gọn, **dựa trên adapter**: mỗi ngách bài toán chỉ là một thư mục adapter, còn fetch / lưu raw / phát hiện thay đổi dùng chung.

```
seeds → fetch (robots, rate-limit, retry) → save raw → parse → validate (Pydantic) → diff → JSONL history
```

## Dùng nhanh
```bash
pip install -e ".[dev]"
crawlkit list
crawlkit run weather        # Open-Meteo, JSON API
crawlkit run rss_news       # RSS VnExpress / Tuổi Trẻ
pytest
```

## Dữ liệu sinh ra (`data/`, đã gitignore)
| Đường dẫn | Nội dung |
|---|---|
| `raw/<adapter>/dt=…/<sha1>.bin` | Bản gốc, parse lại được khi web đổi giao diện |
| `records/<adapter>/dt=…/*.jsonl` | Chỉ bản ghi **mới** hoặc **thay đổi** (`_status`, `_scraped_at`) |
| `state/<adapter>.json` | Hash lần cuối của từng key, để chạy lại không trùng |

## Thêm ngách trong ~15 phút
Tạo `crawlkit/adapters/<ten>/__init__.py`:
```python
class MyNiche(Adapter):
    name = "my_niche"
    schema = MyRecord                 # Pydantic model
    def seeds(self): ...              # URL bắt đầu
    def parse(self, raw): ...         # RawResponse -> list[MyRecord]
    def next_links(self, raw): ...    # (tuỳ chọn) phân trang
    def key(self, rec): ...           # định danh bản ghi qua các lần crawl
ADAPTER = MyNiche
```
Không cần sửa `core/`. Test `test_new_adapter_needs_no_core_change` kiểm tra điều này.

## Đạo đức
Mặc định tôn trọng `robots.txt`, giới hạn tốc độ theo host, User-Agent rõ ràng. Không thu thập dữ liệu cá nhân; chỉ công khai dữ liệu đã tổng hợp.

## Roadmap
- [ ] Playwright fetcher cho trang động
- [ ] Ghi Parquet / DuckDB
- [ ] Cảnh báo Telegram khi lỗi hoặc có sự kiện
- [ ] Adapter: giá vàng/tỷ giá, tin đăng bất động sản
