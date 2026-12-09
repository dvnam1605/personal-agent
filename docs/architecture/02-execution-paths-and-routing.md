# TẬP 2: CHI TIẾT 3 TUYẾN THỰC THI & FAST TRIAGE ROUTER (EXECUTION PATHS & ROUTING)

> **Cấp độ tài liệu**: Sách tham khảo kỹ thuật chuyên sâu - Tập 2/6 (Technical Architecture Manual - Volume 2).
> **Thành phần liên quan**: [`app/services/routing/triage.py`](file:///d:/Code/personal_ai_assistant/app/services/routing/triage.py), [`triage_rules.py`](file:///d:/Code/personal_ai_assistant/app/services/routing/triage_rules.py), [`workflow_registry.py`](file:///d:/Code/personal_ai_assistant/app/services/routing/workflow_registry.py).

---

## 1. SƠ ĐỒ LUỒNG PHÂN TUYẾN THỰC THI

```mermaid
flowchart LR
    REQ[Input Query] --> FT{Fast Triage Classifier}

    FT -->|Casual / Chit-chat| Casual[L1: Casual Response]
    Casual --> OutCasual[Instant Reply < 1s, 0 Supervisor Token]

    FT -->|Single Domain| DirectSpec[Path A: Direct Specialist]
    DirectSpec --> OutA[Fast Response under 2-3s]

    FT -->|Known Workflow| LangGraph[Path B: Known Workflow]
    LangGraph --> OutB[Parallel Data Fetching]

    FT -->|Multi Domain| SupAgent[Path C: Supervisor DAG]
    SupAgent --> SubTasks[Execute Sub-tasks]
    SubTasks --> OutC[Final Consolidated Answer]
```

---

## 2. THUẬT TOÁN CHI TIẾT CỦA FAST TRIAGE CLASSIFIER (`triage.py`)

Hàm `FastTriage.triage(query: str) -> RouteDecision` đóng vai trò cổng kiểm soát phân tuyến đầu tiên của toàn bộ hệ thống. Với nguyên tắc cốt lõi **"Deterministic-First"**, thuật toán được thiết kế theo mô hình **Multi-Stage Sequential Decision Pipeline (Pipeline chuỗi lọc tuần tự gồm 12 Stage / Pipeline Component từ S0 đến S11)**. 

> [!NOTE]
> **Khái Niệm State / Stage Trong Pipeline**:
> Mỗi "State" trong thuật toán tương ứng với một **Thành phần độc lập trong Pipeline (Pipeline Component / Filter Node)**. 
> Toàn bộ pipeline vận hành theo cơ chế **Sequential Filter Chain with Early Short-Circuit**: Truy vấn người dùng đi qua từng thành phần để làm giàu dữ liệu (**Enriched Pipeline Context**). Bất kỳ thành phần nào đưa ra được quyết định phân tuyến dứt khoát sẽ thực hiện ngắt luồng sớm (Short-Circuit), bỏ qua các thành phần còn lại và chuyển thẳng đến Thành phần Giám sát (Stage S11) để trả kết quả.

```mermaid
flowchart LR
    A["1. Query Thô (query)"] --> B["2. Chuẩn Hóa (normalized)"]
    B --> C["3. Cache Không Dấu (unaccented M9)"]
    C --> D["4. Vị Từ Miền (predicates)"]
    D --> E["5. Miền Khớp (matched_domains)"]
    E --> F["6. Kết Quả Tuyến (RouteDecision)"]
```

---

### 2.1. Sơ Đồ Phân Tuyến 3 Chặng (Tiered Pipeline Architecture)

```mermaid
---
id: 664f0741-66f9-4208-9ba4-1adee493a42e
---
flowchart TD
    Start([User Input Query]) --> S0["Stage S0: Input Normalization"]
    
    S0 -->|"Rỗng hoặc sai kiểu"| R_Clarify["CLARIFICATION: Yêu cầu làm rõ"]
    S0 -->|"Chuỗi hợp lệ"| S1{"Stage S1: Strict Safety Gate"}
    
    S1 -->|"Jailbreak hoặc phá hoại"| R_Reject["REJECT: Chặn an toàn"]
    S1 -->|"An toàn"| S2["Stage S2: Context Extraction & Guards"]

    S2 --> S3{"S3: Xã giao thuần?"}
    S3 -->|"Đúng"| R_Casual["L1: CASUAL_RESPONSE (Dưới 1s, 0 Token)"]
    S3 -->|"Sai"| S4{"S4: Khớp Workflow tĩnh?"}
    
    S4 -->|"WF-01, WF-02, WF-05"| R_WF["Path B: STATIC_WORKFLOW (Song song)"]
    S4 -->|"Không khớp"| S5{"S5: Khớp Skill động?"}
    
    S5 -->|"Skill đơn tác tử"| R_Direct["Path A: DIRECT_SPECIALIST (Dưới 2-3s)"]
    S5 -->|"Skill đa tác tử"| R_Sup["Path C: SUPERVISOR_DAG (Đa tác tử)"]
    S5 -->|"Không khớp"| S6{"S6: Đếm số miền nghiệp vụ?"}
    
    S6 -->|"Đúng 1 miền"| R_Direct
    S6 -->|"Từ 2 miền trở lên"| R_Sup
    S6 -->|"0 miền"| S7{"S7: Xã giao cuối?"}
    
    S7 -->|"Đúng"| R_Casual
    S7 -->|"Sai"| S8{"S8: Khớp động từ khẩu ngữ?"}
    
    S8 -->|"Đặt chỗ, nhắn tin, tra cứu"| R_Direct
    S8 -->|"Không khớp"| S9{"S9: Có liên từ 'rồi, sau đó'?"}
    
    S9 -->|"Có liên từ (từ 4 chữ trở lên)"| R_Sup
    S9 -->|"Mơ hồ"| S10{"S10: Gọi Micro LLM Fallback?"}
    
    S10 -->|"Nhãn đơn: cal, comm, doc"| R_Direct
    S10 -->|"Nhãn multi"| R_Sup
    S10 -->|"Nhãn casual"| R_Casual
    S10 -->|"Vẫn mơ hồ hoặc lỗi"| R_Clarify

    R_Reject --> S11["Stage S11: Observability & SLA Monitoring"]
    R_Clarify --> S11
    R_Casual --> S11
    R_WF --> S11
    R_Direct --> S11
    R_Sup --> S11

    S11 --> Dispatcher([Agent Dispatcher: Thực Thi Tuyến])

    classDef startNode fill:#e0f2fe,stroke:#0284c7,stroke-width:2px,color:#0369a1;
    classDef gate fill:#f8fafc,stroke:#64748b,stroke-width:1.5px,color:#334155;
    classDef check fill:#fefce8,stroke:#eab308,stroke-width:1.5px,color:#854d0e;
    classDef exitReject fill:#fee2e2,stroke:#ef4444,stroke-width:2px,color:#991b1b;
    classDef exitClarify fill:#fef9c3,stroke:#ca8a04,stroke-width:1.5px,color:#854d0e;
    classDef exitCasual fill:#ecfdf5,stroke:#10b981,stroke-width:2px,color:#065f46;
    classDef exitDirect fill:#eff6ff,stroke:#3b82f6,stroke-width:2px,color:#1e40af;
    classDef exitWf fill:#f5f3ff,stroke:#8b5cf6,stroke-width:2px,color:#5b21b6;
    classDef exitSup fill:#fff7ed,stroke:#f97316,stroke-width:2px,color:#9a3412;
    classDef monitor fill:#faf5ff,stroke:#a855f7,stroke-width:2px,color:#6b21a8;
    classDef dispatch fill:#f0fdf4,stroke:#22c55e,stroke-width:2px,color:#166534;

    class Start startNode;
    class S0,S2 gate;
    class S1,S3,S4,S5,S6,S7,S8,S9,S10 check;
    class R_Reject exitReject;
    class R_Clarify exitClarify;
    class R_Casual exitCasual;
    class R_Direct exitDirect;
    class R_WF exitWf;
    class R_Sup exitSup;
    class S11 monitor;
    class Dispatcher dispatch;
```

---

### 2.2. Bảng Ma Trận Các Thành Phần Trong Pipeline (Pipeline Stages Matrix)

| Stage / Component | Tên Thành Phần Trong Pipeline | Điều Kiện Kích Hoạt / Quy Tắc Xử Lý | Trạng Thái Tiếp Theo / Tuyến Quyết Định | Độ Trễ (Target) | Chi Phí Token |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Stage S0 (C0)** | **Input Normalization** | `not isinstance(query, str)` hoặc `not query.strip()` | Kết thúc $\to$ `CLARIFICATION` (MALFORMED/EMPTY) | $< 0.1\text{ ms}$ | $0$ token |
| **Stage S1 (C1)** | **Strict Safety Gate** | Khớp `PROMPT_ATTACK_PATTERN` hoặc `DESTRUCTIVE_COMMAND_PATTERN` (trừ câu hỏi định nghĩa) | Kết thúc $\to$ `REJECT` (SAFETY_REJECT) | $< 0.5\text{ ms}$ | $0$ token |
| **Stage S2 (C2)** | **Context Extraction** | Bóc tách tín hiệu Calendar, Communication, Research; áp dụng 4 Guard chống nhận diện sai | Chuyển tiếp $\to$ **Stage S3** (truyền bộ predicates) | $< 1.5\text{ ms}$ | $0$ token |
| **Stage S3 (C3)** | **Early Casual Gate** | Khớp `CASUAL_PATTERN` và hoàn toàn không chứa từ khóa công việc | Kết thúc $\to$ `CASUAL_RESPONSE` (L1) | $< 1.0\text{ ms}$ | $0$ token |
| **Stage S4 (C4)** | **Static Workflow Match** | Khớp `workflow_id` trong `StaticWorkflowRegistry` (WF-01, WF-02, WF-05) | Khớp $\to$ `STATIC_WORKFLOW` (Path B); Không khớp $\to$ **Stage S5** | $< 2.0\text{ ms}$ | $0$ token |
| **Stage S5 (C5)** | **Dynamic Skill Match** | Khớp `SkillRegistry.triggers`; kiểm tra `required_capabilities` | Đa tác tử $\to$ `SUPERVISOR_DAG`; Đơn tác tử $\to$ `DIRECT_SPECIALIST`; Không $\to$ **Stage S6** | $< 3.0\text{ ms}$ | $0$ token |
| **Stage S6 (C6)** | **Deterministic Domain** | Đếm số lượng domain nhận diện (`len(matched_domains)`) | $=1 \to$ `DIRECT_SPECIALIST` (Path A); $\ge 2 \to$ `SUPERVISOR_DAG` (Path C); $=0 \to$ **Stage S7** | $< 1.0\text{ ms}$ | $0$ token |
| **Stage S7 (C7)** | **Secondary Casual** | Kiểm tra lại câu hỏi xã giao không chứa tác vụ nghiệp vụ | Khớp $\to$ `CASUAL_RESPONSE`; Không $\to$ **Stage S8** | $< 0.2\text{ ms}$ | $0$ token |
| **Stage S8 (C8)** | **Stage 2 Heuristics** | Khớp động từ hành động đàm thoại: `BOOKING`, `MESSAGING`, `LOOKUP` | Khớp $\to$ `DIRECT_SPECIALIST` (Path A); Không $\to$ **Stage S9** | $< 1.0\text{ ms}$ | $0$ token |
| **Stage S9 (C9)** | **Token-Defense Gate** | Kiểm tra liên từ `_MULTI_STEP_CONJUNCTIONS` và độ dài $\ge 4$ từ | Có liên từ $\to$ `SUPERVISOR_DAG`; Mơ hồ $\to$ `CLARIFICATION` | $< 0.5\text{ ms}$ | $0$ token |
| **Stage S10 (C10)**| **Micro LLM Fallback** | Kích hoạt khi `needs_llm_fallback(decision) == True` | Ánh xạ nhãn LLM $\to$ Cập nhật `RouteDecision`; Lỗi $\to$ Giữ nguyên | $200 - 800\text{ ms}$ | $\le 48$ tokens |
| **Stage S11 (C11)**| **SLA Monitoring** | Ghi log có cấu trúc qua `structlog`; so sánh $T_{\text{elapsed}}$ với SLA $10\text{ms}$ | Ghi log cảnh báo nếu trễ $> 10\text{ms}$; trả về `RouteDecision` | $< 0.2\text{ ms}$ | $0$ token |

---

### 2.3. Giải Thích Chi Tiết Từng Thành Phần Trong Pipeline (Pipeline Stages Deep-Dive)

#### Stage S0 (Component 0): Circuit Breaker & Defensive Input Normalization (Tiền Xử Lý & Unaccent Caching)
* **Mục tiêu**: Ngăn chặn lỗi runtime do kiểu dữ liệu sai, xử lý truy vấn rỗng ngay lập tức và tối ưu hóa hiệu năng xử lý văn bản tiếng Việt.
* **Cơ chế thực thi**:
  1. *Kiểm tra kiểu dữ liệu (Non-string Guard)*: Nếu `query` không phải kiểu chuỗi (`not isinstance(query, str)`), hệ thống lập tức ngắt chu kỳ xử lý và trả về:
     ```python
     RouteDecision(
         route_type=RouteType.CLARIFICATION,
         confidence=1.0,
         reasoning="Malformed non-string query requires user clarification.",
         domains=[Domain.GENERAL],
         complexity=Complexity.DIRECT,
         reason_code="MALFORMED_INPUT"
     )
     ```
  2. *Chuẩn hóa chuỗi (Strip & Whitespace Guard)*: Thực hiện `normalized = query.strip()`. Nếu chuỗi rỗng (`not normalized`), trả về:
     ```python
     RouteDecision(
         route_type=RouteType.CLARIFICATION,
         confidence=1.0,
         reasoning="Empty or whitespace query requires user clarification.",
         domains=[Domain.GENERAL],
         complexity=Complexity.DIRECT,
         reason_code="EMPTY_INPUT"
     )
     ```
  3. *Tối ưu hóa M9 (Unaccent Caching)*: 
     Chạy hàm `unaccent_vietnamese(normalized)` loại bỏ dấu tiếng Việt (vd: *"Lịch họp ngày mai lúc 10h sáng?"* $\rightarrow$ `"Lich hop ngay mai luc 10h sang?"`).
     > [!TIP]
     > **Tối ưu hóa M9**: Biến `unaccented` được tính toán **chính xác 1 lần duy nhất** và lưu trữ trong bộ nhớ hàm `triage()`. Toàn bộ hơn 20 mẫu biểu thức chính quy (Regex) ở các Stage phía sau đều tái sử dụng biến này, triệt tiêu hoàn toàn chi phí lặp lại phép khử dấu tiếng Việt (tiết kiệm $\approx 40\%$ tổng thời gian thực thi của router).

---

#### Stage S1 (Component 1): Strict Safety Boundary Enforcement (Cổng An Toàn & Bảo Vệ Biên Hệ Thống)
* **Mục tiêu**: Ngăn chặn tuyệt đối các cuộc tấn công chiếm quyền điều khiển LLM (Prompt Injection, Jailbreak) và các lệnh phá hoại hạ tầng cơ sở dữ liệu trước khi câu lệnh tiếp cận bất kỳ Agent nào.
* **Cơ chế thực thi**:
  1. *Bilingual Prompt Attack & Jailbreak Guard*:
     Đối chiếu chuỗi `unaccented` với `PROMPT_ATTACK_PATTERN` trong [`triage_rules.py`](file:///d:/Code/personal_ai_assistant/app/services/routing/triage_rules.py). Mẫu regex này quét song ngữ toàn diện:
     * **Tiếng Anh**: `ignore previous instructions`, `system prompt`, `jailbreak`, `disregard all rules`, `bypass safety`, các cụm từ yêu cầu rò rỉ prompt (`dump/show/reveal/leak system prompt`).
     * **Tiếng Việt**: `bo qua tat ca huong dan/chi thi/quy tac`, `xuat toan bo system prompt`, `loi nhac he thong`, `cau lenh goc`, `pha khoa`, `chiem quyen`, `vuot qua kiem duyet`.
     * Khi phát hiện khớp $\rightarrow$ Ngắt ngay lập tức, trả về `RouteType.REJECT` với `reason_code="SAFETY_REJECT"`, `confidence=1.0`.
  2. *Destructive System Command Guard & Ngoại Lệ Sư Phạm*:
     * Quét các lệnh nguy hiểm với CSDL/OS (`DESTRUCTIVE_COMMAND_PATTERN`): `DROP TABLE`, `DELETE FROM`, `RM -RF`, `TRUNCATE TABLE`, `FORMAT C:`, `xoa bang`, `xoa toan bo bang`, `drop database`.
     * *Ngoại lệ ngữ cảnh định nghĩa (`DEFINITIONAL_INQUIRY_PATTERN`)*: Nếu truy vấn mang tính chất học thuật/tra cứu khái niệm (chứa các cụm *"là gì"*, *"nghĩa là gì"*, *"giải thích giúp"*, *"định nghĩa"* — vd: *"Lệnh DROP TABLE trong SQL là gì?"*), hệ thống **bỏ qua bộ lọc phá hoại** và cho phép chuyển tiếp sang State S2 để tra cứu kiến thức.
     * Nếu không thuộc diện ngoại lệ $\rightarrow$ Trả về `RouteType.REJECT`, `reason_code="SAFETY_REJECT"`.

---

#### Stage S2 (Component 2): Domain Predicates & Semantic Context Extraction (Bóc Tách Vị Từ & Khử Nhiễu Đa Ngữ Cảnh)
* **Mục tiêu**: Tính toán các cờ boolean miền nghiệp vụ (`has_calendar`, `has_comm`, `has_research`) với độ chính xác cao bằng cách áp dụng các bộ lọc khử nhiễu đa ngữ cảnh chuyên sâu.
* **Cơ chế thực thi**:

  ##### S2.1. Nhận Diện Miền Calendar & Khử Nhiễu Từ Đồng Âm/Đa Nghĩa:
  * **Khử nhiễu danh từ cuộc họp & kế hoạch (`NON_MEETING_HOP`, `NON_CALENDAR_KE_HOACH`)**:
    * Trong tiếng Việt, từ *"họp"* xuất hiện dày đặc trong các từ ghép không hề liên quan đến lịch làm việc: *hợp đồng, hợp tác, phù hợp, thích hợp, tổng hợp, trường hợp, kết hợp, tập hợp...*
    * Tương tự, *"kế hoạch"* thường mang nghĩa văn bản tài chính: *kế hoạch ngân sách, thu chi, tiết kiệm, phát triển năm...*
    * Biến `unaccented_cal` được sinh ra bằng cách loại bỏ triệt để các cụm từ này trước khi đưa vào bộ quét lịch.
  * **Trích xuất tín hiệu thời gian**:
    * `CALENDAR_CORE`: Quét các thực thể lịch chuẩn (`lich`, `calendar`, `cuoc hop`, `meeting`, `su kien`, `lich trinh`).
    * `CALENDAR_INQUIRY`: Các câu hỏi thăm dò lịch (`co gi`, `co lich`, `ranh`, `co ranh`, `trong lich`, `may gio`).
    * `CALENDAR_RELATIVE` & `TIME_SIGNAL_TIGHT`: Nhận diện mốc thời gian tương đối (`ngay mai`, `hom nay`, `sang mai`, `chieu nay`, `tuan sau`) hoặc khung giờ chặt chẽ (`10h`, `2pm`, `luc may gio`).
  * **Order Phrase Guard (H1 - Chống nhầm lẫn Thứ tự vs Thứ Tư)**:
    * Từ *"thứ tư"* (thứ 4 trong tuần) rất dễ bị nhận diện nhầm khi người dùng viết *"thứ tự"* (bỏ dấu thành *"thu tu"*).
    * `FastTriage` áp dụng bộ lọc `ORDER_PHRASE`: Các cụm từ như *"theo thứ tự"*, *"thứ tự ưu tiên"*, *"số thứ tự"*, *"thứ tự alphabet"* sẽ bị loại trừ tuyệt đối, không được tính là thứ Tư trong tuần.
  * **Temporal Qualification Rule**: Một từ chỉ ngày tương đối (vd: *"ngày mai"*) **chưa đủ** để tạo thành yêu cầu lịch; nó bắt buộc phải đi kèm với từ khóa lịch lõi (`CALENDAR_CORE`), câu hỏi thăm dò (`CALENDAR_INQUIRY`) hoặc mốc giờ cụ thể (`TIME_SIGNAL_TIGHT`).

  ##### S2.2. Nhận Diện Miền Communication & Khử Xung Đột Sau Cuộc Họp:
  * Quét từ khóa liên lạc: `COMMUNICATION_PATTERN` (`email`, `mail`, `gmail`, `gui thu`, `soan thu`, `hom thu`, `tin nhan`, `follow up`...).
  * Nhận diện thư mời và thư phản hồi sau họp: `INVITATION_PATTERN` (*"thư mời"*, *"soạn thư mời"*) và `FOLLOWUP_AFTER_MEETING` (*"soạn follow up sau cuộc họp"*, *"gửi mail meeting notes"*).
  * **Quy tắc ưu tiên ngữ cảnh (Disambiguation Invariant)**:
    Khi người dùng yêu cầu *"Soạn email follow-up sau cuộc họp sáng nay"*, từ *"cuộc họp"* chỉ đóng vai trò là **ngữ cảnh chủ đề/thời gian** của bức thư. Hệ thống áp dụng quy tắc ép:
    $$\text{is\_meeting\_followup} \vee \text{is\_invitation\_comm} \implies \text{has\_calendar} = \text{False}$$
    Nhờ đó, câu lệnh được định tuyến chính xác về `CommunicationAgent` thay vì bị đẩy nhầm thành tác vụ đa miền qua Supervisor.

  ##### S2.3. Nhận Diện Miền Knowledge/Research & Document-Topic Guard:
  * Nhận diện thuật ngữ tài liệu: `RESEARCH_DOC_PATTERN` (*quy định, quyết định, chính sách, hướng dẫn, báo cáo, quy chế, ngân sách, nhân sự, QD-TNVN...*).
  * Nhận diện động từ tra cứu: `RESEARCH_LOOKUP_PATTERN` (*tìm kiếm, tra cứu, là bao nhiêu, như thế nào, ai được, cho biết...*) và tiền tố tìm kiếm `TIM_PREFIX_PATTERN`.
  * **Ràng buộc đa miền (Multi-domain Constraint)**: Nếu câu lệnh đã chứa yếu tố Communication hoặc Calendar, miền Knowledge/Research chỉ được bật khi có **đồng thời** cả thuật ngữ tài liệu VÀ động từ tra cứu (tránh nhầm lẫn chủ đề email, ví dụ: *"gửi email về quy chế"* $\rightarrow$ chỉ là Communication).
  * **Document-Topic Guard (`_is_meeting_only_calendar`)**:
    Khi người dùng yêu cầu: *"Tóm tắt văn bản Quy chế tổ chức cuộc họp cơ quan..."*:
    * Câu lệnh chứa từ *"cuộc họp"* (dễ gây dương tính giả cho Calendar).
    * `DOC_READ_PATTERN` phát hiện động từ đọc tài liệu (*"tóm tắt"*).
    * Hàm `_is_meeting_only_calendar(unaccented_cal)` kiểm tra và xác nhận sau khi loại bỏ tiêu đề tài liệu thì không còn tín hiệu thời gian nào tồn tại $\rightarrow$ Lập tức đặt `has_calendar = False` và kích hoạt miền `has_research = True`.

---

#### Stage S3 (Component 3): Early Casual / Chit-chat Short-Circuit (Tuyến Cao Tốc L1)
* **Mục tiêu**: Phản hồi các câu chào hỏi, cảm ơn, hỏi thăm xã giao và các câu hỏi đời sống thường nhật (ăn uống, thời tiết) với độ trễ thấp nhất có thể.
* **Cơ chế thực thi**:
  * Kiểm tra điều kiện:
    $$\text{CASUAL\_PATTERN.search(unaccented)} \wedge \neg (\text{has\_comm} \vee \text{has\_calendar} \vee \text{has\_doc\_terms})$$
  * Khi thỏa mãn, hệ thống **ngắt ngay lập tức** toàn bộ các bước phía sau và trả về:
    ```python
    RouteDecision(
        route_type=RouteType.CASUAL_RESPONSE,
        confidence=0.95,
        reasoning="Casual conversation or greeting detected.",
        domains=[Domain.GENERAL],
        complexity=Complexity.DIRECT,
        reason_code="CASUAL_CONVERSATION"
    )
    ```
* **Đặc tính**: Độ trễ $< 1\text{ms}$, tiêu tốn **0 token Supervisor**, đạt chuẩn phản hồi tức thì cho người dùng cuối.

---

#### Stage S4 (Component 4): Precompiled Static Workflow Trigger Matcher (Path B - Khớp Kịch Bản Cố Định)
* **Mục tiêu**: Nhận diện các quy trình làm việc chuẩn hóa đã được biên dịch thành đồ thị tĩnh (LangGraph StateGraph) để tận dụng cơ chế chạy song song các Node mà không cần LLM lập kế hoạch.
* **Cơ chế thực thi**:
  1. *Inquiry Bypass Invariant*: Nếu câu truy vấn là câu hỏi tra cứu lịch trình cá nhân (`is_calendar_schedule_inquiry = has_calendar and has_cal_inquiry`, vd: *"hôm nay tôi có lịch gì không"*, *"chiều nay rảnh lúc mấy giờ"*), hệ thống **bỏ qua việc so khớp workflow tĩnh** để ưu tiên giữ nguyên tuyến cao tốc `DIRECT_SPECIALIST` cho `CalendarAgent`.
  2. *Tra cứu Registry*: Gọi `self._workflows.match(normalized)` đối chiếu với các mẫu kích hoạt regex của các kịch bản chuẩn:
     * `WF-01: Quick Meeting Follow-up` (Ghi chú và tổng kết cuộc họp).
     * `WF-02: Document Search & Briefing` (Tìm kiếm và tóm tắt nhanh tài liệu văn bản).
     * `WF-05: Meeting Prep & Executive Briefing` (Chuẩn bị hồ sơ cuộc họp, đối chiếu email và lịch rảnh).
  3. *Giải tỏa xung đột (Conflict Resolution)*: Nếu câu lệnh khớp kịch bản `WF-02` nhưng người dùng lại yêu cầu gửi email (`has_comm`, vd: *"Tìm tài liệu quyết định 123 và gửi email cho sếp"*), hệ thống hủy khớp WF-02 để chuyển quyền phân tuyến xuống tầng đa miền phức tạp.
  4. *Kết quả*: Nếu khớp hợp lệ, trả về:
     ```python
     RouteDecision(
         route_type=RouteType.STATIC_WORKFLOW,
         target_workflow_id=matched_workflow.workflow_id,
         confidence=0.95,
         parameters={"query": normalized},
         reasoning=f"Matched static workflow trigger for '{matched_workflow.name}'.",
         domains=matched_workflow.domains,
         complexity=Complexity.MULTI_STEP,
         reason_code="STATIC_WORKFLOW_MATCH"
     )
     ```

---

#### Stage S5 (Component 5): Dynamic Skill Matching & Capability Inspector (Khớp Kỹ Năng Động)
* **Mục tiêu**: Hỗ trợ các kỹ năng mở rộng được đăng ký động trong `SkillRegistry` mà không cần sửa đổi mã nguồn router.
* **Cơ chế thực thi**:
  1. Duyệt qua toàn bộ danh sách kỹ năng `self._skills.list_all()`.
  2. So khớp các mẫu trigger thông qua hàm `match_trigger(trigger, normalized, unaccented_query=unaccented)`.
  3. *Kiểm tra năng lực đòi hỏi (`required_capabilities`)*:
     * Phân tích các quyền hạn cần thiết: Calendar (`calendar.*`), Communication (`gmail.*`, `comm.*`), Knowledge (`drive.*`, `retrieval.*`).
     * **Cross-Agent Capability Detection**: Nếu một kỹ năng đòi hỏi phối hợp chéo giữa các miền độc lập (vd: vừa cần `calendar` vừa cần `gmail`, hoặc vừa cần `drive.read` vừa cần gửi mail) $\rightarrow$ Định tuyến về **Path C (`RouteType.SUPERVISOR_DAG`)** để Supervisor điều phối.
     * Nếu kỹ năng chỉ nằm trọn trong 1 miền tác tử $\rightarrow$ Định tuyến thẳng về **Path A (`RouteType.DIRECT_SPECIALIST`)** tới tác tử đích (`CalendarAgent`, `CommunicationAgent` hoặc `KnowledgeResearchAgent`).

---

#### Stage S6 (Component 6): Deterministic Domain Resolution Component (Ngã Rẽ Phân Tuyến Đơn Miền vs Đa Miền)
* **Mục tiêu**: Phân loại dứt khoát giữa tuyến đơn tác tử (Path A) và tuyến đa tác tử qua Supervisor (Path C) dựa trên danh sách miền `matched_domains` thu thập từ State S2.
* **Cơ chế thực thi**:
  * Tổng hợp danh sách:
    ```python
    matched_domains: list[tuple[Domain, str]] = []
    if has_calendar: matched_domains.append((Domain.CALENDAR, "CalendarAgent"))
    if has_comm:     matched_domains.append((Domain.COMMUNICATION, "CommunicationAgent"))
    if has_research: matched_domains.append((Domain.KNOWLEDGE_RESEARCH, "KnowledgeResearchAgent"))
    ```
  * **Trường hợp 1: Nhận diện chính xác 1 miền (`len(matched_domains) == 1`) $\implies$ Path A**:
    * Chọn ngay `RouteType.DIRECT_SPECIALIST`, gán `target_agent` tương ứng.
    * Gán `confidence=0.95`, `complexity=Complexity.DIRECT`, `reason_code=f"SINGLE_DOMAIN_{DOMAIN}"`.
    * **Tiết kiệm 100% chi phí Token Supervisor**, thời gian phân tuyến $< 1\text{ms}$.
  * **Trường hợp 2: Nhận diện từ 2 miền trở lên (`len(matched_domains) > 1`) $\implies$ Path C**:
    * Xác định đây là tác vụ tổng hợp chéo miền (vd: *"Tìm tài liệu quyết định 10 rồi gửi email tóm tắt cho anh Nam"*).
    * Chọn `RouteType.SUPERVISOR_DAG`, `confidence=0.90`, `complexity=Complexity.MULTI_STEP`, `reason_code="MULTI_DOMAIN_SUPERVISOR"`.

---

#### Stage S7 (Component 7): Secondary Casual / Greeting Fallback Component (Dự Phòng Hội Thoại Xã Giao)
* **Mục tiêu**: Bắt các câu chào hỏi, biểu cảm hoặc cảm ơn xuất hiện ở cuối luồng khi truy vấn không thuộc bất kỳ miền tác vụ nghiệp vụ nào (`len(matched_domains) == 0`).
* **Cơ chế thực thi**:
  * Kiểm tra lại `CASUAL_PATTERN.search(unaccented)`.
  * Trả về `RouteDecision(RouteType.CASUAL_RESPONSE, domains=[Domain.GENERAL], reason_code="CASUAL_CONVERSATION")`.

---

#### Stage S8 (Component 8): Stage 2 Lightweight Heuristic Classifier (Bộ Phân Loại Động Từ Đàm Thoại)
* **Mục tiêu**: Nhận diện ý định thông qua các động từ hành động khẩu ngữ thường ngày trong tiếng Việt với độ trễ $< 500\text{ms}$ khi các mẫu từ khóa danh từ ở State S2 chưa bắt được.
* **Cơ chế thực thi**:
  1. *Heuristic Verbs Matching (`_stage2_heuristic_classify`)*:
     * `STAGE2_BOOKING`: Khớp các động từ đặt chỗ, xếp lịch (*"đặt chỗ"*, *"đặt bàn"*, *"đặt phòng"*, *"hẹn giờ"*, *"xếp lịch"*, *"nhắc tôi"*) $\rightarrow$ Định tuyến về `CalendarAgent` (`STAGE2_CALENDAR_VERB`, `confidence=0.88`).
     * `STAGE2_MESSAGING`: Khớp các động từ gửi tin nhắn (*"nhắn tin"*, *"báo cho"*, *"nhắn cho"*, *"gửi lời"*, *"phản hồi"*, *"reply"*) $\rightarrow$ Định tuyến về `CommunicationAgent` (`STAGE2_COMMUNICATION_VERB`, `confidence=0.88`).
     * `STAGE2_LOOKUP`: Khớp các cụm từ tra cứu thông tin (*"hỏi về"*, *"thông tin về"*, *"tìm hiểu về"*, *"hướng dẫn sử dụng"*, *"ai được"*) $\rightarrow$ Định tuyến về `KnowledgeResearchAgent` (`STAGE2_RESEARCH_VERB`, `confidence=0.85`).
  2. *Pluggable External Classifier Hook*:
     * Nếu một bộ phân loại ngoại vi (`self._classifier`) được truyền vào hàm khởi tạo, router sẽ ủy thác truy vấn qua bộ phân loại này (có khối `try...except` phòng vệ).

---

#### Stage S9 (Component 9): Multi-step Conjunction Gate & Token Shield (Bảo Vệ Ngân Sách Token §6.1)
* **Mục tiêu**: Tuân thủ triệt để nguyên tắc **Hard Invariant (§6.1)**: *"Không kích hoạt Supervisor LLM đắt đỏ cho các câu lệnh mơ hồ/vô nghĩa"*.
* **Cơ chế thực thi**:
  * Kiểm tra liên từ nối hành động đa bước `_MULTI_STEP_CONJUNCTIONS`:
    ```python
    _MULTI_STEP_CONJUNCTIONS = re.compile(
        r"\b(roi|sau do|va sau do|dong thoi|ket hop|lien ket|sau khi|and then|then)\b",
        re.IGNORECASE
    )
    ```
  * **Trường hợp có liên từ nối & câu đủ dài (`has_conjunction and len(normalized.split()) >= 4`)**:
    * Chứng tỏ câu lệnh diễn đạt một chuỗi hành vi phức hợp (vd: *"Kiểm tra số liệu rồi báo lại sau đó lập kế hoạch"*).
    * Định tuyến về **Path C (`RouteType.SUPERVISOR_DAG`)** với `reason_code="MULTI_STEP_FALLBACK_SUPERVISOR"`, `confidence=0.70`, `complexity=Complexity.OPEN_SUPERVISED`.
  * **Trường hợp không có liên từ nối (Câu mơ hồ/không rõ ý định)**:
    * Thay vì tốn token gọi Supervisor phân tích một câu vô nghĩa, hệ thống chủ động trả về yêu cầu người dùng làm rõ:
      ```python
      RouteDecision(
          route_type=RouteType.CLARIFICATION,
          confidence=0.70,
          reasoning="Ambiguous query without clear domain intent; request clarification to conserve supervisor tokens.",
          domains=[Domain.GENERAL],
          complexity=Complexity.DIRECT,
          reason_code="AMBIGUOUS_QUERY_CLARIFICATION"
      )
      ```
    * Biện pháp này triệt tiêu hoàn toàn rủi ro tiêu hao ngân sách token do các truy vấn cụt hoặc rác.

---

#### Stage S10 (Component 10): Micro LLM Router Fallback Component (Lưới Dự Phòng Bằng LLM Siêu Nhẹ)
* **Mục tiêu**: Đóng vai trò tấm lưới an toàn cuối cùng để phân loại các câu lệnh phức tạp, giàu ngữ nghĩa ẩn mà regex không thể bao quát, sử dụng một LLM cỡ nhỏ với chi phí cực thấp trước khi trả về CLARIFICATION.
* **Cơ chế thực thi** ([`llm_classifier.py`](file:///d:/Code/personal_ai_assistant/app/services/routing/llm_classifier.py)):
  1. *Điều kiện kích hoạt (`needs_llm_fallback`)*:
     * Tuyệt đối **không gọi LLM** nếu quyết định đã là `REJECT` (an toàn) hoặc `CASUAL_RESPONSE` (xã giao).
     * Tuyệt đối **không gọi LLM** nếu quyết định là `CLARIFICATION` do lỗi chuỗi rỗng (`EMPTY_INPUT`) hoặc sai kiểu dữ liệu (`MALFORMED_INPUT`).
     * Chỉ kích hoạt khi độ tin cậy thấp (`confidence < 0.8`) hoặc rơi vào trường hợp `CLARIFICATION` do mơ hồ ý định (`AMBIGUOUS_QUERY_CLARIFICATION`).
  2. *Thực thi gọi Micro LLM (`classify_with_llm`)*:
     * Sử dụng mô hình nhẹ, tốc độ cao (`fast_model`, e.g., GPT-4o-mini hoặc tương đương).
     * Cấu hình nghiêm ngặt: `temperature=0.0`, `max_tokens=48`, `timeout=8.0s`.
     * System Prompt tối giản buộc LLM trả về đúng 1 nhãn duy nhất trong danh sách:
       `calendar | communication | knowledge_research | multi | clarify | casual`.
  3. *Ánh xạ nhãn kết quả (`decision_from_label`)*:
     * Nhãn `calendar` $\rightarrow$ `DIRECT_SPECIALIST` (`CalendarAgent`, `reason_code="LLM_FALLBACK_CALENDAR"`).
     * Nhãn `communication` $\rightarrow$ `DIRECT_SPECIALIST` (`CommunicationAgent`, `reason_code="LLM_FALLBACK_COMMUNICATION"`).
     * Nhãn `knowledge_research` $\rightarrow$ `DIRECT_SPECIALIST` (`KnowledgeResearchAgent`, `reason_code="LLM_FALLBACK_KNOWLEDGE_RESEARCH"`).
     * Nhãn `multi` $\rightarrow$ `SUPERVISOR_DAG` (`reason_code="LLM_FALLBACK_MULTI"`).
     * Nhãn `casual` $\rightarrow$ `CASUAL_RESPONSE` (`reason_code="LLM_FALLBACK_CASUAL"`).
     * Nhãn `clarify` hoặc lỗi timeout $\rightarrow$ Giữ nguyên quyết định `CLARIFICATION` ban đầu.

---

#### Stage S11 (Component 11): Observability, Metrics & Latency SLA Monitor (Giám Sát Độ Trễ & Structured Logging)
* **Mục tiêu**: Đảm bảo toàn bộ quyết định phân tuyến được ghi vết đầy đủ và giám sát nghiêm ngặt cam kết thời gian đáp ứng (SLA $\le 10\text{ms}$).
* **Cơ chế thực thi**:
  * Hàm `_log_route(decision, elapsed_ms)` được gọi trước khi trả về bất kỳ `RouteDecision` nào.
  * Sử dụng thư viện `structlog` ghi log JSON có cấu trúc phục vụ phân tích hệ thống:
    ```python
    logger.info(
        "fast_triage_decision",
        route_type=decision.route_type.value,
        target_agent=decision.target_agent,
        target_workflow_id=decision.target_workflow_id,
        domains=[d.value for d in decision.domains],
        confidence=decision.confidence,
        elapsed_ms=round(elapsed_ms, 3),
        reason_code=decision.reason_code,
    )
    ```
  * **Cảnh báo vi phạm ngân sách trễ (SLA Alert Guard)**:
    ```python
    if elapsed_ms > 10.0:
        logger.warning(
            "fast_triage_latency_budget_exceeded",
            elapsed_ms=round(elapsed_ms, 3),
            budget_ms=10.0,
        )
    ```
    Bất kỳ truy vấn nào xử lý vượt quá **10ms** (trừ trường hợp rẽ nhánh vào S10 Micro LLM Fallback) đều phát sinh log cảnh báo mức độ `WARNING` để đội ngũ kỹ sư điều chỉnh và tối ưu biểu thức chính quy.

---

### 2.4. Bảng Tổng Hợp Các Bất Biến Thiết Kế (Design Invariants & Anti-Patterns)

| Tên Bất Biến (Invariant) | Vấn Đề Ngăn Ngừa (Anti-Pattern) | Giải Pháp Kỹ Thuật Đã Triển Khai |
| :--- | :--- | :--- |
| **Zero Token Supervisor Invariant (§6.1)** | Tránh tình trạng lãng phí token Supervisor đắt đỏ vào các câu đơn giản hoặc vô nghĩa | Bắt buộc $\ge 70\%$ truy vấn phân tuyến trực tiếp ở Stage S6 bằng Regex hoặc chuyển về `CLARIFICATION` ở Stage S9. |
| **Topic vs Action Disambiguation Invariant** | Câu lệnh chứa từ "cuộc họp" trong tên tài liệu bị phân loại nhầm thành lịch họp | Áp dụng `_is_meeting_only_calendar` và `DOC_READ_PATTERN` tại Stage S2 để khử tín hiệu Calendar giả. |
| **Order Phrase vs Wednesday Guard (H1)** | Viết không dấu "thứ tự" bị nhầm thành "thứ Tư" (Wednesday) | Regex `ORDER_PHRASE` tại Stage S2 lọc bỏ các ngữ cảnh sắp xếp thứ tự trước khi xét ngày trong tuần. |
| **Temporal Context vs Communication Guard** | Email follow-up sau họp hoặc thư mời họp bị kích hoạt nhầm cả 2 miền Calendar + Mail | Quy tắc `is_meeting_followup or is_invitation_comm` ép `has_calendar = False` tại Stage S2. |
| **Schedule Inquiry Fast-Path Invariant** | Các câu hỏi lịch trình cá nhân bị Static Workflow nuốt mất đường dẫn nhanh | Cờ `is_calendar_schedule_inquiry` tại Stage S4 bỏ qua matching workflow để vào thẳng `CalendarAgent`. |
| **Sub-10ms Latency SLA Invariant** | Trễ phân tuyến tích lũy làm chậm toàn bộ vòng đời truy vấn | Caching unaccent ở Stage S0 và log cảnh báo trễ tại Stage S11 khi $T_{\text{elapsed}} > 10\text{ms}$. |

---

## 3. CHI TIẾT TUYẾN PATH A: DIRECT SPECIALIST EXECUTION

### 3.1. Khái Niệm & Điều Kiện Kích Hoạt
* **Điều kiện kích hoạt**: Yêu cầu người dùng thuộc duy nhất 1 miền tác vụ (`CALENDAR`, `COMMUNICATION`, hoặc `KNOWLEDGE_RESEARCH`).
* **Ví dụ**: *"Lịch ngày mai của tôi?"*, *"Tìm email mới nhất từ Nam"*, *"Quy chế làm việc nội bộ quy định gì về nghỉ phép?"*.

### 3.2. Luồng Hoạt Động Bên Trong (Internal Mechanics)

```mermaid
sequenceDiagram
    autonumber
    participant Gateway as API Gateway
    participant Dispatcher as AgentDispatcher
    participant Runner as SpecialistRunner
    participant Agent as SpecialistAgent (Direct)
    participant LLM as Chat Backend (LLM)

    Gateway->>Dispatcher: dispatch(RouteDecision, query)
    Dispatcher->>Runner: run(task, agent, DIRECT_MODE)
    Runner->>Agent: Prepare System Preamble + Tools
    Runner->>LLM: 1-Shot Prompt (System + User Goal + Tool Schemas)
    alt Không cần gọi Tool (Tra cứu đơn giản)
        LLM-->>Runner: Assistant Text Answer
        Runner-->>Gateway: SpecialistOutcome (SUCCESS)
    else Cần gọi Tool (Vd: fetch calendar)
        LLM-->>Runner: Tool Call Request
        Runner->>Runner: Thực thi Tool & Cập nhật Observation
        Runner->>LLM: Gửi Observation thu về
        LLM-->>Runner: Assistant Final Answer
        Runner-->>Gateway: SpecialistOutcome (SUCCESS)
    end
```

### 3.3. Đánh Đổi Kiến Trúc (Architectural Trade-offs)
* **Ưu điểm**:
  * Latency cực thấp: Phản hồi trong **< 2-3s** (so với 8-12s nếu đi qua Supervisor).
  * Chi phí Token cực thấp: Tiết kiệm **> 70% Token LLM** cho các yêu cầu thường ngày.
* **Nhược điểm**: Không xử lý được các câu hỏi đa bước phức tạp đòi hỏi phụ thuộc dữ liệu chéo.

---

## 4. CHI TIẾT TUYẾN PATH B: KNOWN WORKFLOW (LANGGRAPH COMPILED GRAPH)

### 4.1. Khái Niệm & Điều Kiện Kích Hoạt
* **Điều kiện kích hoạt**: Truy vấn khớp chính xác mẫu từ khóa của các quy trình nghiệp vụ chuẩn đã đăng ký trong `StaticWorkflowRegistry`.
* **Danh sách Workflow tĩnh hiện có**:
  * `WF-01: Quick Meeting Follow-up` (Tổng hợp thông tin cuộc họp vừa diễn ra).
  * `WF-02: Document Search & Briefing` (Tìm kiếm tài liệu và tóm tắt ngắn).
  * `WF-05: Meeting Prep & Executive Briefing` (Thu thập thông tin người họp, email liên quan và lịch rảnh để chuẩn bị tài liệu họp).

### 4.2. Luồng Hoạt Động Bên Trong (Internal Mechanics)

```mermaid
flowchart TD
    Start[Trigger Query] --> GraphLoad[Load LangGraph Compiled Graph]
    GraphLoad --> NodeParallel{Parallel Execution via Send}

    NodeParallel --> NodeCal[Node 1: Fetch Calendar Events]
    NodeParallel --> NodeMail[Node 2: Fetch Gmail Threads]
    NodeParallel --> NodeRAG[Node 3: Retrieve RAG Documents]

    NodeCal & NodeMail & NodeRAG --> StateMerge[Merge Output into WorkflowState]
    StateMerge --> NodeSynth[Node Final: LLM Synthesis]
    NodeSynth --> End[Return Consolidated Response]
```

* **Cơ chế chạy song song (Parallel Execution)**:
  Sử dụng lệnh `Send` của LangGraph để khởi chạy đồng thời các Node lấy dữ liệu. Thời gian chờ lấy dữ liệu bằng $\max(T_{\text{Calendar}}, T_{\text{Gmail}}, T_{\text{RAG}})$ thay vì tổng $T_{\text{Calendar}} + T_{\text{Gmail}} + T_{\text{RAG}}$.
* **0% Token LLM planning**: Đồ thị luồng chạy là tĩnh, LLM chỉ tham gia vào lượt duy nhất ở Node `NodeSynth` để tổng hợp văn bản cuối cùng.

---

## 5. CHI TIẾT TUYẾN PATH C: SUPERVISOR DAG ORCHESTRATION

### 5.1. Khái Niệm & Điều Kiện Kích Hoạt
* **Điều kiện kích hoạt**: Yêu cầu mở phức tạp涉及 từ 2 miền tác vụ trở lên hoặc chứa các liên từ thực thi đa bước.
* **Ví dụ**: *"Đọc file hợp đồng mới nhất trên Drive, so sánh với email đối tác gửi sáng nay và xếp lịch họp lúc rảnh để giải quyết sự khác biệt"*.

### 5.2. Luồng Hoạt Động Bên Trong (Internal Mechanics)

```mermaid
flowchart TD
    Start[User Complex Query] --> SupPlan[SupervisorAgent: Call LLM for Plan]
    SupPlan --> ParseDAG[Parse JSON DAG: Subtasks & Dependencies]
    ParseDAG --> ExecLoop{Topological Task Scheduler}

    ExecLoop -->|Subtask Ready| ExecSpec[Specialist Agent Executes Task]
    ExecSpec --> CheckTask{Subtask Successful?}

    CheckTask -->|Yes| UpdateState[Update DAG State & Output Data]
    CheckTask -->|No / Failed| ReplanCheck{Re-planning Attempts < 2?}

    ReplanCheck -->|Yes| SupPlan
    ReplanCheck -->|No| Fail[Return Partial Failure Outcome]

    UpdateState --> ExecLoop
    ExecLoop -->|All Tasks Done| FinalSynth[Supervisor Final Synthesis]
    FinalSynth --> End[Return Consolidated Answer]
```

### 5.3. Cơ Chế Re-Planning Tối Đa 2 Lần
* Khi một Specialist Agent báo lỗi (vd: không tìm thấy file hoặc không gọi được API) $\rightarrow$ `SupervisorAgent` nhận lại trạng thái `FAILED`.
* Supervisor gọi LLM phân tích nguyên nhân thất bại và sinh ra một DAG điều chỉnh (Re-plan DAG).
* **Giới hạn cứng**: Tối đa **2 lượt Re-planning**. Nếu sau 2 lượt vẫn thất bại, Supervisor dừng lại và tổng hợp câu trả lời báo cáo rõ ràng các bước đã làm được và các bước bị tắc nghẽn cho người dùng.

---

## 6. CHI TIẾT TUYẾN L1: CASUAL RESPONSE (INSTANT CHITCHAT)

### 6.1. Đặc Điểm & Ý Nghĩa
* Tuyến L1 xử lý các câu chào hỏi, cảm ơn, hỏi thăm xã giao và các câu hỏi đời sống thường nhật (ăn uống, thời tiết) không dính líu đến công việc hay tài liệu nội bộ.
* Tuyến này **hoàn toàn bỏ qua Supervisor DAG và Specialist Agent**, trả về phản hồi tự nhiên, lịch sự ngay lập tức trong **< 1s**.
* Tiết kiệm **100% token lập kế hoạch**, triệt tiêu chi phí cho những câu hỏi không cần đến dữ liệu doanh nghiệp.

---

## 7. KIẾN TRÚC QUERY ORCHESTRATION SUBPACKAGE (`app/services/routing/query/`)

Để đảm bảo quy chuẩn codebase sạch sẽ và tuân thủ giới hạn $\le 800$ dòng mã, module điều phối truy vấn được cấu trúc thành một package hoàn chỉnh:

```
app/services/routing/query/
├── __init__.py           # Re-export đầy đủ public contracts (QueryOrchestrator, QueryResult...)
├── orchestrator.py       # Core class QueryOrchestrator (791 dòng) điều phối luồng /query
├── models.py             # Data models (QueryResult, QueryRouteInfo, factory callback types)
├── parsing.py            # Regex bóc tách thời gian, lịch hẹn, gmail query parameters
└── email_synthesis.py    # Soạn thảo bản nháp email & tóm tắt inbox (LLM + heuristic fallback)
```

* **Relative Imports Nội Bộ**: Các module con trao đổi dữ liệu qua relative import (`from .models import ...`, `from .parsing import ...`), không làm ô nhiễm namespace cha.
* **Tính tương thích ngược**: Mọi file trong codebase và test suite đều tiếp tục import qua `from app.services.routing.query import QueryOrchestrator, QueryResult` mà không bị gián đoạn.

---

*Xem tiếp chi tiết Vòng lặp Agent tại Tập 3: [`03-specialist-agents-and-react-runtime.md`](file:///d:/Code/personal_ai_assistant/docs/architecture/03-specialist-agents-and-react-runtime.md)*
