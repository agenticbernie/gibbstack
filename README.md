# gibbstack

Bộ khung Harness Engineering cho Claude Code: biến ý tưởng ứng dụng thành các sprint có hợp đồng hành vi, triển khai theo từng lần thử và nghiệm thu độc lập bằng Playwright.

Đây là bộ cấu hình agent và control-plane cục bộ, không phải một ứng dụng đã hoàn thành hoặc một dịch vụ chạy agent tự động. Phiên Claude Code chính đóng vai Orchestrator và gọi ba agent tường minh.

## Luồng làm việc

1. **Planner (Opus)** nhận ý tưởng 1–4 câu, viết đặc tả hành vi và 1–16 sprint theo thứ tự phụ thuộc.
2. **Generator (Sonnet)** soạn hợp đồng cho một sprint rồi dừng, chưa triển khai.
3. **Evaluator (Opus)** rà soát tiêu chí chấp nhận, bổ sung edge cases và ký `APPROVED_BY_EVALUATOR`.
4. **Orchestrator** seal snapshot SHA-256 và bắt đầu attempt.
5. **Generator** triển khai hoặc sửa đúng sprint được giao.
6. **Orchestrator** kiểm tra tính toàn vẹn hợp đồng trước khi bàn giao nghiệm thu.
7. **Evaluator** chạy trình duyệt thật, thao tác nhập/click, kiểm tra toàn bộ tiêu chí, lưu bằng chứng và dọn server.
8. **Orchestrator** kiểm tra báo cáo, chuyển sprint hoặc yêu cầu sửa; tối đa 5 attempts cho mỗi sprint.

## Cấu trúc

```text
.
├── README.md
├── LICENSE
├── CLAUDE.md                      # Giao thức điều phối
├── .mcp.json.example              # Mẫu Playwright MCP, không có credentials
├── .claude/agents/
│   ├── planner.md
│   ├── generator.md
│   └── evaluator.md
└── .harness/
    ├── control.py                 # State, seal, QA validation, server lifecycle
    ├── guard.py                   # PreToolUse guard theo vai trò
    ├── smoke_playwright.py        # Smoke test hạ tầng trên fixture localhost
    ├── qa_report.example.json     # Mẫu FAILED, không phải báo cáo thật
    ├── sprint_board.json          # Board rỗng trước khi có ý tưởng
    ├── tests/test_control.py
    ├── sprints/
    └── evidence/
```

Không kèm spec ứng dụng, sprint cũ, log, PID, lịch sử nghiệm thu hoặc dữ liệu riêng của workspace gốc. Planner tạo `spec.md` khi có yêu cầu thật. `.gitignore` mặc định bỏ qua dữ liệu chạy và cấu hình máy để tránh vô tình push thông tin riêng; muốn version-control một kế hoạch thật, hãy xem xét dữ liệu trước khi thay quy tắc ignore.

## Yêu cầu

- Linux có `/proc` và Python >=3.10; control-plane chỉ dùng standard library, không cần `pip install`.
- Claude Code có hỗ trợ custom subagents, agent-scoped hooks và MCP; có quyền sử dụng các model Opus/Sonnet.
- Node.js >=20, `npx` và Chromium để chạy Playwright MCP.
- Dependency riêng của ứng dụng do Generator lựa chọn và bàn giao, không do bộ khung giả định.

## Thiết lập

Clone repo vào một workspace riêng (không cài trực tiếp vào thư mục home):

```bash
git clone git@github.com:agenticbernie/gibbstack.git
cd gibbstack
```

Trước khi mở phiên Claude Code, thay `__WORKSPACE__` trong `CLAUDE.md` và ba agent bằng đường dẫn tuyệt đối của thư mục clone. Chạy từ thư mục gốc repo:

```bash
python3 -I - <<'PY'
from pathlib import Path
import shlex

root = Path.cwd().resolve()
files = [root / 'CLAUDE.md', *sorted((root / '.claude' / 'agents').glob('*.md'))]
if root == Path.home().resolve():
    raise SystemExit('Use a dedicated workspace, not the home directory')
if not (root / '.harness' / 'control.py').is_file() or len(files) != 4:
    raise SystemExit('Run from the gibbstack repository root')
for path in files:
    text = path.read_text(encoding='utf-8')
    if path.parent.name == 'agents':
        lines = text.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if line.lstrip().startswith('command:'):
                import json
                role = path.stem
                command = f'python3 -I {shlex.quote(str(root / ".harness" / "guard.py"))} {role}'
                lines[index] = '          command: ' + json.dumps(command) + '\n'
        text = ''.join(lines)
    path.write_text(text.replace('__WORKSPACE__', str(root)), encoding='utf-8')
PY
cp -n .mcp.json.example .mcp.json
```

Chỉ tạo `.mcp.json` nếu workspace chưa có file này; nếu tích hợp vào project sẵn có, merge entry `playwright` thay vì ghi đè cấu hình. Sửa `--executable-path` trong `.mcp.json` cho đúng Chromium trên máy (mẫu dùng `/usr/bin/chromium`). Mẫu dùng `@playwright/mcp@latest`; schema có thể thay đổi, nên pin phiên bản đã kiểm chứng nếu cần tái lập môi trường và chạy lại smoke test khi nâng cấp. Không tắt browser sandbox.

Các thay đổi đường dẫn là cấu hình cục bộ; không cần commit chúng vào template. Nếu di chuyển workspace sau khi đã cấu hình, cập nhật lại đường dẫn tuyệt đối trong `CLAUDE.md` và cả ba agent, không chỉ chạy lại đoạn thay placeholder.

## Kiểm tra và sử dụng

```bash
python3 -I .harness/control.py validate-board
python3 -I -m unittest discover -s .harness/tests -v
python3 -I .harness/smoke_playwright.py
claude
```

`validate-board` trả board rỗng hợp lệ trước khi có ý tưởng; đó không phải dấu hiệu sản phẩm hoàn thành. Unit tests dùng workspace tạm, không sửa board hiện tại. Smoke test khởi chạy Playwright MCP và fixture localhost, ghi kết quả tại `.harness/evidence/setup-*`; đây chỉ là kiểm tra hạ tầng, không nghiệm thu ứng dụng. Nó có thể tải package MCP qua `npx`.

Trong Claude Code, duyệt trust/MCP khi được yêu cầu; kiểm tra `/agents` có `planner`, `generator`, `evaluator` và `/mcp` có Playwright. Khởi động lại phiên sau khi thay agent/hooks nếu cần. Không bật bypass permissions hoặc thay các hook an toàn toàn cục.

Gửi một yêu cầu, ví dụ:

> Dùng gibbstack để xây ứng dụng quản lý công việc cá nhân: thêm việc, đánh dấu hoàn thành và giữ dữ liệu sau khi tải lại trang.

Orchestrator tuân theo `CLAUDE.md`; các agent chỉ chạy khi được delegate đúng vai trò. Không cần Workflow hay Agent SDK.

## Control-plane

Các lệnh thao tác một sprint do Orchestrator gọi đúng thứ tự (ví dụ ID `01`):

```bash
python3 -I .harness/control.py activate 01
# Generator: DRAFT CONTRACT ONLY; Evaluator: CONTRACT REVIEW ONLY
python3 -I .harness/control.py seal 01
python3 -I .harness/control.py begin 01
# Generator triển khai đúng attempt vừa bắt đầu
python3 -I .harness/control.py after-generator 01
# Orchestrator ghi runtime.json từ bàn giao thực; Evaluator chạy E2E
python3 -I .harness/control.py finish 01
```

Không chạy cả khối như script tự động: mỗi đoạn cần agent bàn giao và kiểm tra state tương ứng. Evaluator chỉ được dùng Bash để gọi `server-start`, `server-status`, `server-stop` với đường dẫn helper tuyệt đối; nó dùng Playwright MCP để test. `runtime.json` gồm `cwd` trong workspace, mảng `argv` thực tế, `port`, `ready_path`, `timeout_seconds`; không dùng chuỗi shell hoặc đoán script framework.

Khi tiếp tục sau gián đoạn, đọc board, attempt, feedback, báo cáo và server state trước. Không tăng lại attempt đang triển khai, không dùng báo cáo cũ và không ghi đè hợp đồng đã seal. Chi tiết phục hồi và giới hạn vai trò nằm trong `CLAUDE.md`.

## Điều kiện nghiệm thu

- 100% tiêu chí `AC-XX` của hợp đồng phải PASSED và có bằng chứng thật trong đúng attempt.
- Cả bốn điểm `completeness`, `functionality`, `ui_design`, `code_quality` đều phải >=8.0/10; không lấy trung bình.
- Báo cáo phải đúng sprint, attempt và contract hash; không có failure reasons hoặc console/network errors được báo cáo.
- Phải dùng browser thật và dọn server do Harness sở hữu, kể cả khi lỗi.
- Báo cáo thiếu, sai schema, stale hoặc tự mâu thuẫn bị từ chối. Hết 5 attempts thì dừng để người dùng quyết định.

## Giới hạn bảo mật

Hooks và SHA-256 là lớp kiểm soát vai trò/tính toàn vẹn, **không phải sandbox OS** hay chữ ký mật mã độc lập. Các agent cùng UID, Bash, dependency scripts, dev server và browser code vẫn có thể gây side effects; validator cũng không tự chứng minh mọi tuyên bố trong báo cáo là thật.

Nếu chạy source/agent không đáng tin, cần user/container riêng, source read-only cho Evaluator, evidence writable riêng, control-plane/snapshot ngoài quyền Generator và runtime không có secrets. Bộ khung không tự thiết lập cách ly này. Không kill tiến trình lạ khi cổng bận.

## License

MIT License. Xem [LICENSE](LICENSE).
