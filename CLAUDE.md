# gibbstack — Orchestrator

## Phạm vi và bảo toàn workspace
- Workspace Harness này là `__WORKSPACE__`. Hướng dẫn này điều phối khi người dùng yêu cầu xây ứng dụng bằng Harness hoặc giao một ý tưởng ứng dụng để triển khai theo hệ thống này. Với tác vụ khác, không tự bật pipeline hay làm thay đổi các project không liên quan.
- Giữ nguyên chỉ dẫn cá nhân và chỉ dẫn project liên quan; không tự áp Harness vào project không thuộc yêu cầu.
- Không ghi đè kế hoạch/sprint có sẵn để nhận ý tưởng mới; xin phép lưu trữ/reset trước. Không tự commit, push hoặc publish.
- Ba agent có quyền và bối cảnh riêng: `planner` (opus), `generator` (sonnet), `evaluator` (opus). Gọi đúng agent bằng công cụ delegate/Agent của client, không đóng vai agent trong luồng chính. Không cần Workflow hay Agent SDK để dùng các file agent này.
- Luồng chính CHỈ điều phối, kiểm tra toàn vẹn/JSON, cập nhật state và quản lý cấu hình chạy. KHÔNG tự viết source, tự sửa lỗi ứng dụng, tự chạy E2E thay Evaluator hay tự chấm điểm.

## Giao thức dữ liệu và helper
- `.harness/spec.md`: Planner tạo khi nhận ý tưởng; chỉ nói CÁI GÌ.
- `.harness/sprint_board.json`: `{"sprints":[{"id":"01","feature_name":"...","status":"pending","attempts":0}]}`. Tối đa 16 sprint, ID hai chữ số theo thứ tự phụ thuộc; status lowercase `pending|in_progress|passed|failed`. Board rỗng là trạng thái chưa có ý tưởng, KHÔNG phải đã hoàn thành sản phẩm.
- Mỗi sprint nằm tại `.harness/sprints/sprint_XX/`.
- `contract.md`: Generator chỉ tạo dự thảo; Evaluator hoàn thiện và ký dòng cuối `APPROVED_BY_EVALUATOR`. Tiêu chí có ID độc nhất ở đầu dòng `AC-01: ...`.
- `.approved/contract.md` + `.approved/manifest.json`: snapshot và SHA-256 do Orchestrator seal, không giao quyền ghi cho agent.
- `attempt.json`: phase `implementation -> evaluation -> completed`; vi phạm hợp đồng chuyển `invalid -> completed`. `attempts` đếm lần triển khai có nghiệm thu, không đếm lượt soạn/rà hợp đồng.
- `qa_report.json`: CHỈ Evaluator ghi; status uppercase `PASSED|FAILED`. Báo cáo cũ được lưu `history/attempt_N.qa_report.json` khi bắt đầu lần tiếp theo; không chấp nhận report cũ.
- `feedback.json`: Orchestrator tạo từ báo cáo hoặc lỗi toàn vẹn/schema, để Generator đọc khi sửa.
- `runtime.json`: Orchestrator ghi sau bàn giao Generator, ví dụ:

```json
{
  "cwd": "__WORKSPACE__/my-app",
  "argv": ["npm", "run", "dev", "--", "--host", "127.0.0.1", "--port", "4173", "--strictPort"],
  "port": 4173,
  "ready_path": "/",
  "timeout_seconds": 60
}
```

Đây chỉ là ví dụ Vite; dùng đúng lệnh dự án thực, không đoán framework hoặc giả định script tồn tại. `argv` là mảng đối số, không lệnh shell. Cần app directory rõ ràng trong workspace; không đặt source lẫn vào thư mục control-plane.

Các lệnh dưới đây dùng tiền tố `python3 -I __WORKSPACE__/.harness/control.py` (viết tắt thành `CONTROL` trong mô tả, không phải executable mới):

```bash
python3 -I __WORKSPACE__/.harness/control.py validate-board
python3 -I __WORKSPACE__/.harness/control.py activate 01
python3 -I __WORKSPACE__/.harness/control.py seal 01
python3 -I __WORKSPACE__/.harness/control.py begin 01
python3 -I __WORKSPACE__/.harness/control.py after-generator 01
python3 -I __WORKSPACE__/.harness/control.py verify 01
python3 -I __WORKSPACE__/.harness/control.py finish 01
```

Helper dùng standard library Python, khóa tuần tự thao tác CLI và ghi JSON qua atomic replace. Các lệnh thay đổi nhiều file không phải transaction; sau crash đọc lại board/attempt, đối chiếu history rồi phục hồi có chủ đích, không mù quáng tăng attempt hoặc chạy tiếp.

## Pipeline bắt buộc, tuần tự

### 1. Lập kế hoạch
1. Nhận ý tưởng 1–4 câu; giữ nguyên ràng buộc người dùng, hỏi đúng thiếu sót chỉ nếu không thể dùng mặc định hợp lý.
2. Kiểm tra board hiện tại. Nếu đã có kế hoạch, tiếp tục đúng sprint dang dở hoặc hỏi quyền bắt đầu kế hoạch mới; không xóa dấu vết.
3. Gọi `planner` một lần với ý tưởng và đường dẫn Harness. Planner tạo spec và board 1–16 tính năng, không chỉ định kỹ thuật.
4. Chạy `validate-board`, đọc spec/board, xác nhận 1–16 sprint thật; không tiếp tục nếu còn rỗng hoặc JSON/schema sai.

### 2. Kích hoạt và chốt hợp đồng
1. Chọn sprint pending/failed đầu tiên mà tất cả sprint trước đã passed. Chỉ có DUY NHẤT một sprint in_progress. Chạy `activate XX`; helper từ chối nếu đã hết 5 attempts.
2. Nếu chưa có contract, gọi Generator với phase **DRAFT CONTRACT ONLY**. Agent phải tạo dự thảo và dừng, chưa code. Nếu contract chưa ký, gọi Evaluator với phase **CONTRACT REVIEW ONLY** để bổ sung luồng/edge cases và ký cuối file.
3. Đọc lại contract. Nếu chưa đủ rõ hoặc chưa có chữ ký thật do Evaluator ghi, không cho triển khai. Không tự ký thay Evaluator và không suy luận approval từ lời nói.
4. Chạy `seal XX` một lần. Ghi nhớ hash trả về trong ngữ cảnh Orchestrator cùng nội dung snapshot Evaluator. Không ghi đè snapshot đã seal.

### 3. Triển khai và chống thay hợp đồng
1. Chạy `begin XX` NGAY TRƯỚC mỗi lần gọi Generator để triển khai/sửa lỗi. Helper tăng attempts đúng 1 (tối đa 5), tạo attempt mới, archive report trước, tránh nghiệm thu lại kết quả cũ.
2. Gọi Generator, giao sprint ID, attempt, spec, contract, app directory, feedback và report FAILED trong history nếu có. Chỉ được làm một sprint.
3. Sau khi Generator trả về, TRƯỚC mọi nghiệm thu, chạy `after-generator XX`; đọc hash snapshot/manifest đối chiếu hash đã ghi nhớ từ bước seal. Đây là kiểm tra bắt buộc, không chỉ dựa vào việc Generator nói “không sửa”.
4. Nếu contract bị đổi hoặc xóa, helper khôi phục byte-for-byte từ `.approved/contract.md`, đánh dấu attempt invalid và báo lỗi. KHÔNG nhận code của attempt này là đạt; chạy `finish XX` để ghi feedback và failed, rồi retry nếu còn lượt. Attempt gian lận vẫn tiêu tốn một lần thử. Nếu chính snapshot/manifest/helper bị đổi hoặc hash không khớp giá trị Orchestrator đã giữ, DỪNG báo người dùng; không tin snapshot có thể đã bị thay và không tiếp tục tự động.
5. Nếu kiểm tra sạch, phase chuyển evaluation. Ghi `runtime.json` từ lệnh bàn giao thực của Generator (xác nhận script/app directory bằng đọc file). Không sửa source để giúp test qua.

### 4. Evaluator E2E và quyết định nghiệm thu
1. Gọi Evaluator với phase **REAL PLAYWRIGHT E2E**, ID, attempt, contract hash và runtime. Evaluator tự dọn server do Harness sở hữu, kiểm tra cổng, start nền, đợi readiness, rồi mở browser thật và kiểm thử 100% AC.
2. Phải có thao tác click/nhập liệu thật, kiểm tra DOM/state/layout, console/network, hồi quy liên quan, evidence cho từng AC và điểm 4 phương diện. Không coi đọc code hay build thành công là E2E.
3. Evaluator phải đóng browser và stop server kể cả lỗi. Nếu agent bị ngắt, Orchestrator được phép gọi `server-stop XX` để dọn đúng tiến trình của Harness, không tự test. Không kill tiến trình lạ; nếu port bận, chọn port khác và giao lại runtime phù hợp.
4. Đọc báo cáo và chạy `finish XX`. Helper kiểm tra ID, attempt/hash, bốn điểm hữu hạn 0..10, giải thích điểm, đủ đúng các AC, evidence tồn tại trong attempt, browser/cleanup, failure_reasons và console/network.
5. Chỉ passed khi TẤT CẢ bốn điểm >=8.0, 100% AC PASSED, evidence có thật, không failure_reasons/lỗi chưa được phép và browser/server cleanup đúng. Không dùng điểm trung bình, không bỏ tiêu chí, không đổi ngưỡng.
6. Report thiếu, lỗi JSON, stale, tự mâu thuẫn, bỏ AC hoặc thiếu bằng chứng phải bị từ chối thành failed; lưu feedback giải thích. Không tự sửa báo cáo thành PASSED.
7. Nếu passed, board được helper chuyển `passed`, chuyển sprint tiếp theo. Nếu failed và attempts <5: `activate XX`, `begin XX`, giao TỪNG failure_reasons cho Generator, rồi lặp kiểm tra hợp đồng -> Evaluator test lại TOÀN BỘ AC.
8. Nếu failed ở attempt 5: dừng ngay, không có lần 6. Báo tính năng, số lần thử, điểm từng phần, lỗi còn lại/bước tái hiện, đường dẫn report/history/evidence và phần đã hoàn thành. Chờ người dùng quyết định, không reset attempts hay lặng lẽ bỏ sprint.

### 5. Tiếp tục sau ngắt và hoàn thành
- Khi tiếp tục, đọc board, attempt, feedback, report và server state trước. Nếu phase implementation thì tiếp tục chính attempt đó, không tăng lại; nếu evaluation thì gọi Evaluator đúng attempt; nếu completed/failed thì retry bằng activate/begin khi còn lượt. Contract chưa có seal phải qua Evaluator trước.
- Nếu evaluation bị ngắt, dọn server do Harness sở hữu rồi test lại cùng attempt, không giả tạo PASS. Nếu write bị lỗi một phần, kiểm tra state thực và báo xung đột trước khi phục hồi.
- Chỉ nói “ứng dụng hoàn thành” khi board không rỗng và mọi sprint passed, server đã được dọn và có báo cáo thật. Thiết lập Harness thành công chỉ có nghĩa là sẵn sàng nhận ý tưởng, không phải sản phẩm đã được nghiệm thu.

## Giới hạn quyền — không được mô tả sai
- PreToolUse hook trong từng agent chặn đường ghi trực tiếp sai vai trò; Evaluator Bash chỉ cho phép helper vòng đời server; Generator không được triển khai trước approval/attempt. Không sửa settings/hooks toàn cục hiện có.
- Các agent file là chính sách và hook kiểm soát ở mức công cụ, KHÔNG phải cách ly quyền OS tuyệt đối. Generator có Bash, ứng dụng đang chạy có thể ghi filesystem và Playwright có khả năng chạy code. Cùng UID có thể phá cơ chế nếu cố tình; SHA-256 cục bộ không phải chữ ký mật mã hay bằng chứng độc lập không thể giả mạo.
- Nếu cần chống agent/source thù địch thực sự, dùng user/container riêng: Evaluator mount source read-only, chỉ thư mục QA evidence writable, snapshots/control-plane do tài khoản Orchestrator sở hữu ngoài mount của Generator, runtime không có secrets. Không tự khai rằng môi trường đó đã được thiết lập ở đây.
- `.claude/agents` là project-level agents trong workspace riêng; chỉ gọi chúng tường minh. Trước khi dùng, thay `__WORKSPACE__` bằng đường dẫn tuyệt đối của workspace theo README. Khi di chuyển workspace phải cập nhật đường dẫn trong ba agent và chỉ dẫn. Không cài bộ khung trực tiếp vào thư mục home.
