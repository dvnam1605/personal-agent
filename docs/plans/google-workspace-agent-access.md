# Quy định truy cập Workspace cho AI agent của Google — đánh giá cho dự án

- **Ngày đánh giá:** 2026-12-10.
- **Nguồn đã đọc:** [thông báo 24/11/2026](https://workspaceupdates.googleblog.com/2026/11/mcp-servers-cli-standardized-usage-tiers-now-available.html), [hướng dẫn cấu hình MCP server](https://developers.google.com/workspace/guides/configure-mcp-servers), [AI Tools Addendum](https://workspace.google.com/terms/ai-tools), [OAuth client cho AI agent](https://support.google.com/cloud/answer/15549257), [mô hình sử dụng](https://developers.google.com/workspace/tools-safety).
- **Chưa đọc:** trang danh sách tool của từng MCP server, bảng giá quota, Workspace API Billing Terms.

## Kết luận ngắn

Dự án gần như chắc chắn nằm trong phạm vi quy định. Từ **1/2/2027**, agent bên ngoài vẫn gọi thẳng REST API sẽ bị **giới hạn ở quota hạng Standard** (5.000 request/ngày/project/sản phẩm cho MCP; REST bị cap Standard bất kể chọn hạng nào). Các trang **không nói** REST sẽ bị chặn hẳn. AI Tools Addendum cũng có hiệu lực từ 1/2/2027; vi phạm có thể dẫn tới bị hạn chế hoặc chấm dứt quyền truy cập. Hạng Scaled tính phí từ **1/4/2027**; với Gmail, Calendar, Drive qua MCP thì tính từ request đầu tiên.

Với một trợ lý cá nhân ít người dùng, quota Standard có lẽ đủ. Rủi ro lớn hơn là **điều khoản về dữ liệu** của Addendum, không phải quota.

## Vì sao dự án thuộc phạm vi

- Addendum định nghĩa "GWS Access Tool" rất rộng, và mục 1 bắt buộc dùng Google MCP khi tool đó "is or is driven by an AI Agent". Các lời gọi do specialist ReAct hoặc planner quyết định (`app/harness/tool_executor.py`, `app/agents/specialist/*`) rõ ràng thuộc loại này.
- Ngoại lệ "internal use" chỉ áp dụng cho project dùng trong cùng một tổ chức Google Workspace, có super admin, OAuth audience internal và **không có màn hình consent bên ngoài**. Dự án dùng consent bên ngoài cho từng người dùng, nên không khớp.
- Các đường code tất định (handler theo luật trong `app/services/routing/query/*`, worker chủ động) *có thể* nằm ngoài mục 1, vì mục này chỉ nói tới tool "driven by" một AI. Các trang không vạch ranh giới này. Addendum còn cấm "obfuscate … to avoid classification", nên không nên dựa vào cách phân loại này.

## Ảnh hưởng tới code hiện tại

| Chỗ | Hiện trạng | Việc cần làm |
|---|---|---|
| `app/integrations/google_gmail/adapter.py`, `google_calendar.py`, `google_drive/adapter.py`, `google_tasks.py`, `google_contacts.py` | Gọi thẳng `googleapis.com` | Đường agentic nên đi qua `gmailmcp/calendarmcp/drivemcp/tasksmcp.googleapis.com/mcp/v1` (Streamable HTTP, Bearer token). Contacts/People: kiểm tra có MCP server chưa. |
| OAuth client (`app/core/settings/google.py`, `app/services/google/auth/*`) | Một client cho mọi luồng | Tạo **client thứ hai** có tích "Use this client for an AI-powered agent" (việc trong Google Cloud console, phải làm bằng tay). Token của client cũ có lẽ không được MCP server nhận, nên người dùng phải consent lại qua client mới. Web client cần `access_type=offline`. |
| Đường ghi | `propose_action` → duyệt → `ApprovalExecutionService` | Giữ nguyên. MCP server có form elicitation riêng cho thao tác nhạy cảm; coi đó là lớp thứ hai, không thay cho duyệt của mình. |
| `app/services/routing/query/conversation_memory.py` | Lưu tiêu đề mail và trang đã mở vào metadata hội thoại | Addendum 2(a): chỉ được lưu/xử lý dữ liệu người dùng để làm "active, user-authorized tasks". 2(d): phải xoá khi người dùng ngắt kết nối hoặc thu hồi quyền. Cần thêm bước xoá khi revoke. |
| `run_evidence` snapshot, log, trace LangSmith | Có thể chứa nội dung mail/lịch | Cùng các điều 2(a), 2(d). Tracing LangSmith (mới thêm, tắt mặc định) gửi nội dung tới bên thứ ba: chỉ bật khi đã cân nhắc điều này. |
| Eval / training | `scripts/benchmarks/export_rejected_approvals.py` chỉ xuất câu yêu cầu, tên tool, tên tham số và lý do | Addendum 2(f) cấm dùng dữ liệu Workspace để "model training, fine-tuning, evaluation dataset building". **Không** đưa nội dung mail/lịch/Drive vào gold set hoặc dữ liệu huấn luyện decision judge. Corpus của judge hiện lấy từ file cục bộ `data/`, không qua Drive API. |
| Embedding / chỉ mục bộ nhớ dẫn xuất từ dữ liệu Workspace | Hiện corpus RAG không ingest từ Drive | Nếu sau này ingest Drive: Addendum gọi "vector embeddings, memory indexes" là Google Technical Information, giới hạn lưu **30 ngày** (2(b)). |

## Thứ tự đề xuất

1. **Trước 1/2/2027:** tạo OAuth client có cờ agent; thêm xoá dữ liệu Google đã lưu khi người dùng revoke; ghi rõ trong tài liệu rằng tracing gửi nội dung ra ngoài.
2. **Sau đó:** viết một MCP client mỏng (Streamable HTTP) đặt sau các adapter hiện có, dùng cho `LiveToolExecutor` của đường agentic. Giữ REST cho đường tất định cho đến khi rõ ranh giới. LangChain 1.4 có `langchain.mcp` nhưng dự án chưa phụ thuộc `langchain`; client tự viết là đủ.
3. **Trước 1/4/2027:** chọn Standard hay Scaled cho project sau khi xem số request thực tế. Số liệu token/lời gọi trong `request_metrics` giúp ước lượng.

## Còn chưa rõ

- REST từ client không có cờ agent có bị chặn hẳn không, hay chỉ bị cap quota.
- Đường tất định có cần đi qua MCP không.
- Danh sách tool đầy đủ của từng MCP server, nhất là các thao tác ghi lịch và Drive mà dự án đang dùng.

## Cập nhật 2026-12-11 (vòng kiểm chứng thứ hai)

Đọc lại bốn trang chính thức của Google (bài Workspace Updates 24/11/2026, AI Tools Addendum, `tools-safety` cập nhật 9/12/2026, `configure-mcp-servers`). Các điểm thay đổi hoặc bổ sung so với phần trên:

- **Cờ agent có thể bật trên OAuth client sẵn có.** Chỉ cần client thứ hai khi client hiện tại không đổi được hoặc còn phục vụ tính năng không-agent. Với OAuth uỷ quyền người dùng, cờ này là bắt buộc để gọi MCP server; thiếu cờ thì hiện trả lỗi invalid token chung chung (mục Known issues).
- **MCP client phải hỗ trợ form elicitation.** Endpoint `/mcp/v1` chặn lệnh gọi tool bằng lỗi `MissingRequiredClientCapability` (JSON-RPC -32021) nếu client không khai báo capability này. Endpoint dự phòng `/mcp/v1self` chỉ lộ các tool chạy được không cần xác nhận. Định dạng là spec elicitation phi trạng thái 2026-07-28 (`resultType: input_required`, `requestState`, `inputResponses`); mọi `tools/call` đều có thể trả `InputRequiredResult`. Cần kiểm tra SDK MCP Python đã hỗ trợ chưa trước khi chọn "client tự viết".
- **Google tự cưỡng chế xác nhận** cho gửi email, sửa sự kiện lịch chia sẻ, cập nhật hoặc đưa file vào thùng rác. Xác nhận đang chờ hết hạn sau 7 ngày; phê duyệt đã lưu hết hạn sau 90 ngày. Nên ánh xạ `input_required` vào thẻ duyệt hiện có để người dùng chỉ bấm một lần, và giữ nguyên bước duyệt của dự án.
- **Quota Standard** là tới 5.000 request/ngày cho mỗi project, mỗi sản phẩm. Câu hỏi "REST có bị chặn hẳn không" ở mục trên có câu trả lời: hậu quả được ghi rõ chỉ là giới hạn quota, nhưng cả hai trang vẫn dùng chữ "must", nên đó vẫn là không tuân thủ điều khoản.
- **Vẫn chưa rõ:** định nghĩa "driven by an AI Agent" cho trường hợp LLM chỉ soạn đề xuất còn backend ghi sau khi duyệt; cách xử lý tài khoản gmail.com cá nhân. Hai chủ đề trên diễn đàn Google developer hỏi đúng điều này và chưa có nhân viên Google trả lời.
- Một agent đọc được (chưa kiểm chứng chéo) rằng OAuth server của Google không hỗ trợ Dynamic Client Registration, nên MCP client phải cấu hình sẵn client ID và secret từ biến môi trường.

## Đã làm (2026-12-14): MCP client cho đường đọc của agentic

- `app/integrations/google_mcp/client.py`: client JSON-RPC qua Streamable HTTP phi trạng thái. Mỗi request mang bearer token, header `MCP-Protocol-Version: 2026-07-28` và `_meta` khai báo capability `elicitation.form`; đọc được cả phản hồi JSON lẫn SSE. Khi Google trả `input_required`, client trả về `ConfirmationRequest` và **không tự trả lời form**; lời đáp (nếu có) phải gửi lại đúng tool và tham số cùng `requestState`.
- `app/integrations/google_mcp/read_tools.py`: ánh xạ 12 tool đọc của app sang tool MCP (lịch: `list_events`, `search_events`, `get_event`; Gmail: `search_threads`, `get_message`, `get_thread`; Drive: `search_files`, `get_file_metadata`, `read_file_content`; Tasks: `list_tasks`). Giờ có offset được đổi sang giờ địa phương không offset; truy vấn Drive `q` được viết lại sang cú pháp có cấu trúc (`title contains`, `parentId =`). `get_free_busy` và `find_free_slots` vẫn đi REST vì `suggest_time` không tương đương.
- `app/tools/google_mcp.py` và `default_tool_factories`: bật bằng `GOOGLE_MCP__ENABLED` (tắt mặc định). Chỉ các tool đọc có trong bảng ánh xạ đi qua MCP; tool ghi vẫn bị `LiveToolExecutor` từ chối và vẫn thực thi qua duyệt + `ApprovalExecutionService` bằng REST.
- Nếu Google yêu cầu xác nhận cho một lệnh đọc, lệnh đó thất bại kèm nội dung yêu cầu; không có gì đồng ý thay người dùng.

Chưa làm: chuyển đường ghi sang MCP (cần ánh xạ `input_required` vào thẻ duyệt), chạy thử với Google thật. Trước khi bật cờ: bật bốn dịch vụ MCP trong Google Cloud, đánh dấu OAuth client là AI agent, cho người dùng kết nối lại Google, rồi kiểm tra `tools/list` trả về đúng tên và tham số như trong bảng ánh xạ.

### Kiểm tra thật (2026-12-14)

- Bản giao thức `2026-07-28` bắt buộc header `Mcp-Method` (và `Mcp-Name` cho `tools/call`); thiếu thì Google trả HTTP 400 "Header mismatch". Tài liệu Google không nhắc tới; client đã gửi hai header này.
- Mọi tool đọc trong bảng ánh xạ chạy được với tài khoản thật, khoảng 0,4–1,7 giây mỗi lệnh.
- `/mcp/v1self` **vẫn** đòi xác nhận khi kết quả tìm Drive có file người khác chia sẻ, trái với tài liệu ("chỉ trả mục không cần duyệt"). Vì vậy khi Google đòi xác nhận cho `search_files`, app tìm lại một lần với `owner = 'me'` và ghi chú cho agent rằng file được chia sẻ đã bị bỏ qua. Lọc `sharedWithMe = false` không có tác dụng.
- `read_file_content` đọc được PDF, Word, Excel, PowerPoint, Google Docs/Sheets/Slides, txt, csv và ảnh (đã thử trên tài khoản thật). File nhị phân (ví dụ `.pack`, kiểu `application/octet-stream`) không có chữ; khi đó app trả thông tin file kèm lý do, giống đường REST trả `text_content` rỗng.
- Cấu hình đang dùng: `GOOGLE_MCP__ENABLED=true`, `GOOGLE_MCP__ENDPOINT_PATH=/mcp/v1self`.

## Đã làm (2026-12-14): hỏi đáp một file Drive trong chat

Trước đây câu "tóm tắt file X trên Google Drive" đi vào kho tài liệu nội bộ, vì đường luật không có lệnh đọc file Drive và đường agentic chỉ chạy cho yêu cầu nhiều lĩnh vực. Nay có lệnh riêng (`app/services/routing/query/commands/drive_files.py`, dịch vụ ở `app/services/drive_files/`):

- **Nhận câu hỏi:** câu phải nêu tên file và "Drive" (`tóm tắt file X trên Drive`, `trong tài liệu X trên drive, …`). Câu xóa, chia sẻ, đổi tên, tìm hay liệt kê vẫn đi đường cũ.
- **Tìm và đọc:** tìm theo tên (`name contains`). File trùng tên đúng thì đọc bản sửa gần nhất và báo cho người dùng; nhiều file gần giống thì liệt kê để người dùng chọn. Đọc qua MCP khi bật cờ (Google tự chuyển PDF, Office, Google Docs sang chữ), không thì qua REST (export Google Docs/Sheets/Slides; PDF bằng PyMuPDF, DOCX đọc trực tiếp). Chỉ dùng scope đọc.
- **Trả lời:** nội dung file vào model trong khối `<drive_document>` theo cùng quy tắc ranh giới chống injection; câu trả lời được làm "trơ" Markdown (không tạo được link hay ảnh) và luôn kèm dòng nguồn trỏ tới file.
- **Hỏi tiếp:** bộ nhớ hội thoại giữ ID và tên file (không giữ nội dung); file được đọc lại mỗi lượt. Câu trỏ về file ("trong file đó", "tài liệu này") hoặc nhắc tên file thì trả lời từ file. Câu lẽ ra vào kho nội bộ hay cần hỏi lại, ngay sau khi đọc file, được *giả định* là hỏi về file: nếu model báo file không có thông tin (dấu `KHONG_CO_TRONG_FILE`) hoặc file không đọc được, câu đó đi tiếp sang kho nội bộ. Lượt nào được trả lời từ nguồn khác thì file được đóng, nhưng app vẫn nhớ file: câu "trong file đó" sau này vẫn quay lại được file (cũng theo kiểu giả định).

Kiểm tra thật qua API, ba lượt trong một hội thoại, file CV PDF trên Drive qua `/mcp/v1self`: lượt tóm tắt mất 8,8 giây, hai lượt hỏi tiếp mỗi lượt khoảng 5 giây. Cả ba lượt đều đúng số liệu trong file.

Đã sửa thêm cùng ngày: câu hỏi kho nội bộ ngay sau khi đọc file không còn bị trả lời từ file. Kiểm tra thật bốn lượt: tóm tắt CV → hỏi kỹ năng mềm (từ file) → hỏi quy định nghỉ phép (sang kho nội bộ) → hỏi lại "trong file đó, …" (quay lại đúng file).
