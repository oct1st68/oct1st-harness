Tôi muốn bạn nâng cấp toàn bộ workflow làm việc hiện tại của chính bạn, bao gồm Claude Code, skill flow, harness, Herdr và cơ chế phối hợp với các agent bên ngoài.

Đây là yêu cầu triển khai thực tế. Hãy thực hiện đến khi hoàn thành, không dừng ở phân tích, đề xuất hoặc lập kế hoạch.

Sử dụng mục "Improve Claude Code's workflow" trong skill flow và áp dụng chính quy trình hiện tại để triển khai việc nâng cấp này.

Tôi cho phép bạn chỉnh sửa các skill, hook, script, harness, tài liệu, cấu hình và những thành phần liên quan thuộc hệ thống workflow cá nhân của tôi trong phạm vi cần thiết. Được phép sử dụng các agent hiện có để điều tra, triển khai, review và verify.

Không push, merge, deploy, xóa dữ liệu cá nhân, thay đổi credential hay tự cấp thêm quyền ngoài phạm vi yêu cầu.

# 1. Mục tiêu tổng thể

Tôi muốn tiếp tục sử dụng cách làm việc hiện tại:

Tôi → Claude Code trong Herdr → flow → harness → các agent chuyên môn.

Tôi chỉ cần giao việc bằng ngôn ngữ tự nhiên cho Claude Code. Claude tự hiểu mục tiêu, lựa chọn quy trình, phân công, theo dõi, xử lý lỗi và nghiệm thu.

Các mục tiêu cần tối ưu:

- Giảm thời gian hoàn thành công việc.
- Giảm token và context mà Claude Lead sử dụng.
- Giảm chi phí điều phối giữa các agent.
- Giảm số vòng implementation → review → fix.
- Tăng tỷ lệ hoàn thành ngay lần đầu.
- Tận dụng hợp lý quota của các provider hiện có.
- Tăng khả năng chạy song song.
- Giảm số lần cần người dùng can thiệp.
- Có khả năng tiếp tục công việc khi session bị gián đoạn.
- Duy trì chất lượng code và mức độ kiểm chứng.
- Có số liệu để đánh giá và cải thiện workflow theo thời gian.

Không mặc định rằng càng nhiều agent càng tốt.

Chọn quy trình ít tốn kém nhất nhưng vẫn đáp ứng độ khó, rủi ro và tiêu chí nghiệm thu của công việc.

# 2. Điều tra hệ thống hiện tại trước khi sửa

Đọc và đánh giá đầy đủ các thành phần liên quan, bao gồm:

- ~/.claude/skills/flow/SKILL.md
- Toàn bộ references của flow.
- ~/.claude/harness/
- harness.py
- herdr_role.py
- lead.py
- gate.py
- enforce.py
- tracker.py
- Dashboard và statusline.
- Các hook Claude Code.
- Các agent definitions.
- Các script chọn model, quota, fallback.
- Cấu hình liên quan đến Pi, Codex, Antigravity và Copilot.
- Các file CLAUDE.md, AGENTS.md và instructions liên quan.
- Bộ test hiện có.
- Dữ liệu harness ledger và lịch sử thực thi hiện có.

Tự tìm thêm những thành phần liên quan mà danh sách trên còn thiếu.

Trong workspace sau đã có một bản triển khai thử nghiệm do Codex chuẩn bị:

~/Projects/mon-hoc/flow-upgrade/

Hãy đọc toàn bộ thư mục này.

Bản thử nghiệm bao gồm các thành phần như:

- install.py
- workflow.py
- budget.py
- routing.md
- batch.py
- test.sh

Sử dụng nó làm tài liệu tham khảo và tận dụng những phần đúng.

Không chạy installer một cách mù quáng. Kiểm tra logic, compatibility, bảo mật, khả năng rollback và các trường hợp lỗi trước khi tích hợp.

Nếu bản thử nghiệm có thiết kế chưa tốt, hãy sửa hoặc thay bằng implementation phù hợp hơn.

Không giả định rằng cấu hình đang chạy giống hoàn toàn bản mà Codex đã kiểm tra trước đó.

Trước khi thay đổi:

- Xác định source of truth của từng thành phần.
- Kiểm tra symlink và đường dẫn thực.
- Kiểm tra những thay đổi chưa commit của người dùng.
- Sao lưu những file sẽ thay đổi.
- Ghi lại baseline của workflow hiện tại.
- Xác định các quy tắc đang mâu thuẫn nhau giữa skill, hook và harness.

Không để tồn tại hai phiên bản workflow cùng điều khiển một hành vi theo hai cách khác nhau.

# 3. Kiến trúc mục tiêu

Giữ các thành phần hiện tại nhưng phân chia trách nhiệm rõ ràng.

## Claude Code — Lead

Chịu trách nhiệm:

- Hiểu yêu cầu người dùng.
- Xác định mục tiêu và phạm vi.
- Đặt tiêu chí nghiệm thu.
- Đánh giá độ khó và rủi ro.
- Chọn quy trình.
- Ra quyết định kỹ thuật.
- Giải quyết mâu thuẫn giữa các agent.
- Xử lý ngoại lệ.
- Nghiệm thu kết quả cuối cùng.
- Báo cáo cho người dùng.

## flow — Workflow policy

Chịu trách nhiệm:

- Phân loại công việc.
- Quy tắc chọn lane.
- Quy tắc chọn agent.
- Quy tắc escalation.
- Quy tắc review và verification.
- Điều kiện hoàn thành.
- Quy tắc sử dụng skill chuyên môn.
- Quy tắc xử lý các loại công việc khác nhau.

Giữ flow là đầu vào duy nhất của Claude Code chính.

## Harness — Execution

Chịu trách nhiệm thực thi các thao tác có quy tắc rõ ràng:

- Dispatch agent.
- Terminal management.
- Parallel execution.
- Dependency management.
- Task state.
- Handoff.
- Checkpoint.
- Retry.
- Fallback.
- Model routing.
- Quota management.
- Metrics.
- Recovery.
- Worktree management.
- Báo cáo trạng thái.

Chuyển dần những thao tác điều phối lặp lại từ prompt của Claude xuống code trong harness.

Những quyết định cần hiểu ngữ nghĩa, đánh giá chất lượng hoặc xử lý trade-off vẫn thuộc về Lead.

## Herdr — Workspace

Tiếp tục sử dụng Herdr để:

- Hiển thị terminal của các agent.
- Theo dõi tiến độ.
- Tái sử dụng terminal.
- Cho phép người dùng quan sát và can thiệp.
- Quản lý nhiều công việc độc lập.

Giữ compatibility với các backend Herdr hiện có.

Không xây thêm một tầng AI manager phía trên Claude Code.

# 4. Thiết kế lại flow thành 5 lane

Thay thế cách phân luồng quá cứng hiện tại bằng 5 lane.

## Lane 1 — Instant

Áp dụng cho:

- Hỏi đáp.
- Giải thích một đoạn code.
- Đọc một file nhỏ.
- Kiểm tra một giả định kỹ thuật.
- Truy vấn thông tin đã có sẵn trong project.
- Những công việc read-only có phạm vi hẹp.

Quy trình:

User → Lead → Response

Yêu cầu:

- Không bắt buộc gọi Scout.
- Không bắt buộc tạo spec.
- Không bắt buộc mở terminal.
- Không bắt buộc tạo task ledger cho câu hỏi thông thường.
- Lead được đọc trực tiếp trong ngân sách cho phép.
- Nếu phát hiện phạm vi rộng hơn thì tự chuyển lane.

## Lane 2 — Fast

Áp dụng cho:

- Đổi text.
- Sửa typo.
- Thay đổi CSS nhỏ.
- Thay đổi cấu hình đơn giản, ít rủi ro.
- Thay đổi cục bộ có tiêu chí kiểm tra rõ ràng.

Quy trình:

User → Lead → Worker → Self-check → Done

Yêu cầu:

- Lead viết task packet ngắn.
- Không bắt buộc Planner.
- Không bắt buộc Scout nếu đã đủ context.
- Worker tự đọc diff và chạy focused checks.
- Có thể bỏ Reviewer riêng với thay đổi thực sự đơn giản, ít rủi ro và có bằng chứng kiểm tra.
- Thay đổi giao diện vẫn cần kiểm tra hành vi phù hợp.
- Nếu phát sinh rủi ro thì tự nâng lane.

## Lane 3 — Standard

Áp dụng cho:

- Bug thông thường.
- Tính năng nhỏ.
- Refactor cục bộ.
- Thay đổi có logic nghiệp vụ với phạm vi giới hạn.

Quy trình:

User → Lead → Worker → Reviewer → Done

Yêu cầu:

- Lead tự viết mini-spec.
- Không mặc định gọi Planner.
- Điều tra root cause trước khi sửa bug.
- Worker triển khai và tự kiểm tra.
- Reviewer độc lập đánh giá.
- Gọi Verifier khi cần kiểm tra sản phẩm chạy thật.
- Chỉ gọi Scout hoặc Researcher khi thiếu thông tin.

## Lane 4 — Complex

Áp dụng cho:

- Tính năng nhiều module.
- Refactor lớn.
- Thay đổi có nhiều dependency.
- Công việc có kiến trúc chưa rõ.
- Công việc cần nhiều worker.

Quy trình dự kiến:

Lead
→ Scout và Researcher chạy song song khi cần
→ Arch nếu cần quyết định kiến trúc
→ Planner
→ Independent Workers
→ Integration
→ Reviewer và Verifier
→ Lead Acceptance

Yêu cầu:

- Có spec đầy đủ.
- Có requirements, task IDs và acceptance checks.
- Có dependency graph phù hợp.
- Có ownership rõ ràng giữa các worker.
- Chia việc song song khi thực sự độc lập.
- Kiểm tra kết quả tích hợp.
- Review và verify trên cùng phiên bản code ổn định.

## Lane 5 — Critical

Áp dụng cho:

- Authentication.
- Authorization.
- Security.
- Database migration.
- Thay đổi có nguy cơ mất dữ liệu.
- Payment và tiền.
- Concurrency.
- Permission.
- Thay đổi khó rollback.
- Những thay đổi có ảnh hưởng nghiêm trọng nếu sai.

Quy trình:

Investigation
→ Architecture assessment
→ Spec
→ Acceptance criteria
→ Rollback plan
→ Implementation
→ Independent review
→ Integration and regression tests
→ Independent verification
→ Lead acceptance

Yêu cầu:

- Ưu tiên đánh giá rủi ro trước khi xét kích thước diff.
- Một thay đổi vài dòng vẫn có thể thuộc Critical.
- Không bỏ review độc lập để tiết kiệm token.
- Không tự hạ mức kiểm tra chỉ vì đã hết quota của model ưu tiên.
- Không tuyên bố hoàn thành khi chưa có bằng chứng phù hợp.
- Giữ nguyên các giới hạn cần người dùng quyết định.

# 5. Dynamic routing và escalation

Lane được chọn ban đầu có thể thay đổi trong quá trình thực hiện.

Triển khai cơ chế tự động nhận biết và xử lý:

- Fast phát hiện phải sửa nhiều module → Standard hoặc Complex.
- Standard thiếu root cause → Scout hoặc điều tra bổ sung.
- Worker phát hiện spec mâu thuẫn với code → trả về người viết spec.
- Worker phát hiện thay đổi public interface ngoài dự kiến → đánh giá lại phạm vi.
- Hai worker cần sửa cùng một file → chia lại ownership hoặc serialize.
- Reviewer phát hiện lỗi nghiêm trọng → tăng mức kiểm tra.
- Phát hiện ảnh hưởng dữ liệu, quyền truy cập hoặc security → Critical.
- Worker fail lặp lại cùng nguyên nhân → đổi cách tiếp cận hoặc model.
- Scout chứng minh một bước không còn cần thiết → bỏ bước chưa thực hiện nếu vẫn đáp ứng tiêu chí nghiệm thu.

Không hỏi người dùng mỗi lần chuyển lane trong phạm vi đã được giao.

Ghi lại lane ban đầu, lane cuối cùng và lý do chuyển lane.

Không cho phép hạ lane nhằm né kiểm tra bắt buộc.

# 6. Điều chỉnh quyền của Claude Lead trong Herdr

Hiện Lead bị hạn chế đọc file project quá mức.

Hãy sửa đồng bộ skill, hook và harness để Lead có thể đọc trực tiếp khi có lợi.

Ngân sách ban đầu đề xuất:

- Tối đa 3 file source.
- Tối đa 300 dòng tổng cộng cho một yêu cầu nhỏ.

Lead cần được phép:

- Đọc file hoặc hàm đã biết vị trí.
- Kiểm tra một giả định.
- Đọc phần diff liên quan.
- Đọc bằng chứng để nghiệm thu.
- Đọc báo cáo và artifact từ các agent.

Đọc artifact của agent, tài liệu workflow và task state không nên tiêu hao ngân sách đọc source project.

Lead vẫn phải giao Scout khi:

- Cần tìm hiểu codebase diện rộng.
- Cần đọc nhiều module.
- Cần trace dependency phức tạp.
- Vượt ngân sách đọc trực tiếp.

Giữ nguyên mô hình Lead không trực tiếp sửa project code trong Herdr. Việc triển khai giao cho Worker.

Không mở rộng quyền đọc sang secret, credential, private key hoặc các file nhạy cảm ngoài phạm vi yêu cầu.

Không vô hiệu hóa toàn bộ gate để thực hiện thay đổi này.

Đảm bảo quota đọc:

- Reset đúng theo yêu cầu thực của người dùng.
- Không reset khi agent gửi message về Lead.
- Không bị tính sai khi nhiều tool call chạy đồng thời.
- Không thay đổi ngoài ý muốn hành vi của subagent hoặc worker.
- Không tạo đường vòng để vượt giới hạn hiện có.

# 7. Model routing theo độ khó và dữ liệu

Giữ các provider đang sử dụng.

Định hướng ban đầu:

- Lead: Claude Code.
- Scout: Copilot.
- Researcher: Antigravity, fallback theo quota hiện có.
- Arch: Codex reasoning.
- Planner: Codex reasoning hoặc model phù hợp hiện có.
- Worker đơn giản: Pi + DeepSeek Flash.
- Worker phức tạp: Codex.
- Reviewer: Antigravity hoặc Claude độc lập.
- Verifier: Antigravity hoặc model có khả năng kiểm tra phù hợp.

Kiểm tra model thực tế và khả năng hỗ trợ trước khi áp dụng.

Không hardcode tên model đã lỗi thời nếu harness hiện có cơ chế lựa chọn động.

Cơ chế chọn model cần xét:

- Task type.
- Difficulty.
- Risk.
- Available quota.
- Current availability.
- Historical first-pass rate.
- Historical failure rate.
- Thời gian hoàn thành.
- Số vòng sửa trung bình.
- Chi phí tổng để hoàn thành một task.
- Khả năng thực hiện công việc của từng model.
- Context hiện có của agent.

Giữ các quy tắc fallback đang hoạt động tốt.

Ví dụ:

- Thay đổi đơn giản ưu tiên model nhanh và rẻ.
- Debug phức tạp ưu tiên model reasoning tốt.
- Refactor nhiều module ưu tiên model có lịch sử tốt với loại việc đó.
- Worker đang giữ context hữu ích được ưu tiên khi sửa lỗi liên quan.
- Worker fail cùng nguyên nhân hai lần cần được đánh giá lại.
- Critical cần review độc lập phù hợp.

Khi chưa đủ dữ liệu, sử dụng policy mặc định và ghi rõ lý do lựa chọn.

Không thay đổi routing chỉ dựa trên vài task.

Không đánh giá model chỉ dựa vào tổng số lỗi vì độ khó các task có thể khác nhau.

# 8. Parallel execution

Triển khai khả năng chạy song song thực tế trong harness.

Các trường hợp cần hỗ trợ:

- Scout và Researcher.
- Nhiều worker có ownership độc lập.
- Reviewer và Verifier trên cùng stable revision.
- Nhiều focused checks độc lập.
- Nhiều task độc lập trong workspace khác nhau.

Không chạy song song khi có dependency chưa hoàn thành.

Mỗi worker cần có:

- Task ID.
- Scope.
- Owned files hoặc directories.
- Allowed interfaces.
- Dependencies.
- Acceptance checks.
- Output artifact.

Nếu hai worker cần sửa cùng file:

- Chia lại phạm vi.
- Hoặc định nghĩa integration owner.
- Hoặc chạy tuần tự.

Không để hai worker tự do ghi đè file của nhau.

Reviewer và Verifier phải kiểm tra cùng phiên bản code. Nếu có sửa đổi sau review, đánh dấu các kết quả liên quan là stale và chạy lại những kiểm tra bị ảnh hưởng.

Hỗ trợ giới hạn concurrency có thể cấu hình.

Không mở tất cả agent từ đầu session nếu chưa cần.

Ưu tiên tái sử dụng terminal và agent đang giữ context phù hợp.

# 9. Task state, checkpoint và handoff

Xây dựng cơ chế lưu trạng thái cho từng task.

Thiết kế tham khảo:

flow-<task-id>/
├── task.json
├── request.md
├── acceptance.md
├── spec.md
├── decisions.md
├── research/
│   ├── scout.md
│   └── researcher.md
├── workers/
│   ├── worker-a.md
│   └── worker-b.md
├── checks/
│   ├── review.md
│   ├── verification.md
│   └── tests.log
├── metrics.json
└── result.md

Không bắt buộc tạo mọi file cho task nhỏ.

Task state cần có đủ thông tin để phục hồi:

- Task ID.
- Original request.
- Project path.
- Git branch hoặc worktree.
- Revision liên quan.
- Lane.
- Phase.
- Owner.
- Agent và model.
- Dependencies.
- Completed tasks.
- Pending tasks.
- Failed tasks.
- Retry count.
- Acceptance criteria.
- Artifact paths.
- Timestamp.
- Decisions.
- Blockers.

Thiết kế trạng thái ví dụ:

created
investigating
planning
ready
implementing
reviewing
verifying
fixing
blocked
completed
failed
cancelled

Dùng state machine hoặc cơ chế tương đương nếu phù hợp.

Yêu cầu kỹ thuật:

- Atomic writes.
- Locking khi cần.
- Idempotent operations.
- Không ghi đè state giữa các task.
- Không tạo ledger trùng khi retry finish.
- Không lưu credential hoặc nội dung nhạy cảm không cần thiết.
- Có retention và cleanup hợp lý.
- Phân biệt artifact tạm thời với checkpoint cần giữ qua reboot.

Harness quản lý task state tổng.

Agent ghi báo cáo riêng và có thể đọc artifact chung được phép truy cập.

Không bắt Lead phải đọc rồi diễn đạt lại toàn bộ thông tin giữa các agent.

# 10. Giảm context và token

Thiết kế handoff theo nguyên tắc agent chỉ nhận thông tin cần thiết.

Agent không cần toàn bộ lịch sử cuộc trò chuyện nếu task packet và artifact đã đủ.

Báo cáo ngắn cho Lead nên có dạng:

STATUS: PASS
TASK: T2
CHANGED: 3 files
TESTS: 18 passed
RISKS: None identified
REPORT: workers/worker-b.md

Báo cáo đầy đủ lưu trong file.

Các quy tắc:

- Không gửi toàn bộ source qua prompt nếu agent có thể tự đọc.
- Không lặp lại nội dung đã có trong spec.
- Không scout lại code chưa thay đổi.
- Không đọc lại artifact không thay đổi nếu đã có đủ thông tin.
- Không đưa log dài vào context Lead khi chưa cần.
- Không truyền toàn bộ context của task trước sang task không liên quan.
- Tái sử dụng agent khi context cũ còn hữu ích.
- Dùng context mới khi task thay đổi đáng kể.
- Gắn report với revision và phạm vi liên quan.
- Có thể invalidation cache khi file liên quan thay đổi.

Lead vẫn phải đọc đủ bằng chứng để chịu trách nhiệm nghiệm thu.

# 11. Worker self-check

Mọi Worker cần thực hiện vòng kiểm tra nội bộ trước khi bàn giao.

Quy trình:

Implement
→ Run focused tests
→ Read own diff
→ Check against acceptance criteria
→ Fix detected issues
→ Report
→ Independent review khi lane yêu cầu

Worker cần kiểm tra:

- Đúng phạm vi.
- Đúng yêu cầu.
- Không làm mất thay đổi của người dùng.
- Không tạo regression đã biết.
- Không để debugging code hoặc thay đổi ngoài phạm vi.
- Test phù hợp.
- Typecheck, lint, build khi cần.
- Mỗi requirement có bằng chứng tương ứng.

Không được coi việc Worker tự báo PASS là bằng chứng đầy đủ cho những task cần kiểm tra độc lập.

# 12. Retry, fallback và failure recovery

Phân loại nguyên nhân thất bại trước khi quyết định retry.

Các nhóm lỗi tối thiểu:

- Quota.
- Rate limit.
- Timeout.
- Provider unavailable.
- Terminal disconnected.
- Environment.
- Dependency.
- Implementation.
- Specification.
- Architecture.
- Review.
- Verification.
- Missing information.
- Permission.
- Unknown.

Cách xử lý:

Quota hoặc provider unavailable:
- Chuyển sang provider phù hợp theo fallback policy.

Timeout:
- Kiểm tra agent còn chạy hay không trước khi retry.

Terminal disconnected:
- Khôi phục từ task state và artifact.
- Kiểm tra diff trước khi mở worker thay thế.

Implementation fail:
- Trả bằng chứng cụ thể cho worker cũ.

Spec fail:
- Trả lại người viết spec.

Architecture fail:
- Gọi Arch đánh giá lại.

Missing information:
- Gọi Scout hoặc Researcher khi đúng vai trò.

Repeated failure:
- Sau hai lần fail cùng nguyên nhân, đánh giá lại root cause, scope và model.
- Không tiếp tục gửi cùng prompt vô hạn.

Permission:
- Không tự động tìm cách vượt quyền.
- Không retry vô hạn.
- Thông báo người dùng khi thực sự cần quyết định.

Có retry budget và giới hạn rõ ràng.

Không tạo vòng lặp vô hạn giữa Worker, Reviewer và Planner.

# 13. Recovery và resume

Cho phép tiếp tục công việc khi:

- Claude bị compact context.
- Claude Code session bị đóng.
- Herdr terminal bị đóng.
- Agent mất kết nối.
- Provider hết quota.
- Máy restart.
- Worker đã sửa code nhưng chưa gửi báo cáo.

Khi resume:

1. Đọc task state.
2. Kiểm tra project và worktree.
3. Kiểm tra Git diff hiện tại.
4. Kiểm tra terminal hoặc agent còn hoạt động.
5. Kiểm tra artifact còn hợp lệ.
6. Xác định bước hoàn thành gần nhất có bằng chứng.
7. Tiếp tục từ bước cần thiết.

Không chạy lại toàn bộ quy trình nếu không cần.

Không tự động rollback hoặc ghi đè phần việc đã thực hiện khi chưa kiểm tra.

# 14. Git worktree và nhiều task độc lập

Bổ sung hỗ trợ Git worktree cho các công việc độc lập trong cùng repository.

Yêu cầu:

- Tạo worktree theo task khi phù hợp.
- Theo dõi mapping task ↔ worktree ↔ branch.
- Kiểm tra trạng thái trước khi tạo.
- Không làm mất uncommitted changes.
- Không mặc định tạo worktree từ HEAD nếu task phụ thuộc thay đổi chưa commit.
- Không tự merge.
- Không tự push.
- Không xóa worktree còn thay đổi chưa lưu.
- Hỗ trợ liệt kê và kiểm tra worktree đang hoạt động.
- Cleanup an toàn các worktree do harness tạo khi được phép.

Hỗ trợ nhiều Claude Lead độc lập trên nhiều workspace Herdr.

Không để task ID, checkpoint, quota state hay terminal name xung đột giữa các workspace.

# 15. Metrics và ledger

Mở rộng harness ledger hiện tại và giữ khả năng đọc dữ liệu cũ.

Ghi những trường phù hợp sau:

- task_id
- task_type
- initial_lane
- final_lane
- difficulty
- risk
- worker_model
- reviewer_model
- verifier_model
- provider
- wall_time
- first_pass
- fail_rounds
- failure_reason
- retry_count
- fallback_count
- handoff_count
- lead_tokens
- total_tokens
- verification_level
- findings
- verdict
- reopened
- escalation_reason
- timestamp

Chỉ ghi số liệu đo được.

Nếu provider không cung cấp token thì lưu unknown hoặc null. Không tự bịa số liệu.

Phân biệt rõ:

- Worker fail do code.
- Worker fail do spec.
- Agent fail do quota.
- Review phát hiện lỗi thực.
- Test fail do environment.
- Task phải mở lại sau khi báo hoàn thành.

Định nghĩa first-pass rõ ràng và nhất quán.

Không dùng một chỉ số duy nhất để đánh giá chất lượng model.

Ledger hiện tại từng ghi nhận baseline:

- 50 task.
- 38 task có ít nhất một vòng fail.
- 59 vòng fail.

Hãy kiểm tra lại số liệu hiện tại trước khi sử dụng baseline này vì ledger có thể đã thay đổi.

# 16. Dashboard và self-improvement

Mở rộng dashboard, CLI hoặc statusline hiện có để xem được:

- Số task theo lane.
- Số task theo model.
- First-pass rate.
- Thời gian hoàn thành trung bình và median.
- Số vòng sửa.
- Nguyên nhân fail phổ biến.
- Số lần fallback.
- Token của Lead nếu đo được.
- Tỷ lệ verified.
- Tỷ lệ reopened.
- Task đang chạy.
- Task bị blocked.
- Phân bố quota nếu có dữ liệu.

Hỗ trợ các lệnh tương đương:

harness stats
harness stats --last 50
harness stats --by-model
harness stats --by-lane
harness failures --group-by cause
harness optimize --suggest

Có thể điều chỉnh tên lệnh theo conventions hiện có.

Hệ thống cần có khả năng đề xuất cải tiến dựa trên dữ liệu.

Ví dụ:

- Planner đang được gọi quá nhiều cho task nhỏ.
- Model A thường fail với refactor.
- Một loại task đang bị scout lặp lại.
- Nhiều lỗi đến từ specification.
- Một bước gây thời gian chờ lớn.
- Một provider có tỷ lệ timeout cao.

Áp dụng sample threshold hợp lý.

Phân biệt correlation và nguyên nhân thực sự.

Không tự động sửa các permission gate, giảm review bắt buộc hoặc thay đổi chính sách bảo mật dựa trên metrics.

Cho phép tự tối ưu các lựa chọn routing trong phạm vi policy đã được định nghĩa và có rollback.

# 17. CLI và automation

Đánh giá các lệnh hiện tại rồi bổ sung giao diện tương đương nếu cần.

Ví dụ:

harness task create
harness task list
harness task show
harness task update
harness task resume
harness task finish
harness task cancel

harness dispatch
harness dispatch --parallel

harness worktree create
harness worktree list
harness worktree status

harness stats
harness failures
harness optimize

harness doctor

Không bắt buộc dùng đúng những tên trên nếu kiến trúc hiện tại có cách tốt hơn.

Ưu tiên backward compatibility.

Những lệnh cũ đang được hook, skill hoặc người dùng sử dụng phải tiếp tục hoạt động hoặc có migration rõ ràng.

CLI cần:

- Exit code có ý nghĩa.
- Error message rõ ràng.
- Machine-readable output khi phù hợp.
- Validation input.
- Không dùng shell interpolation thiếu an toàn.
- Không thực hiện lại thao tác đã hoàn thành ngoài ý muốn.
- Có help và ví dụ sử dụng.

Không xây một framework khổng lồ nếu có thể mở rộng harness hiện tại bằng implementation đơn giản hơn.

# 18. Giảm độ phức tạp của skill flow

Sau khi chuyển các thao tác deterministic xuống harness, hãy xem lại toàn bộ skill flow.

Mục tiêu:

- Giảm lượng instruction Lead phải đọc mỗi session.
- Loại bỏ quy tắc trùng lặp.
- Loại bỏ hướng dẫn đã lỗi thời.
- Tránh mâu thuẫn giữa các reference.
- Chỉ load reference theo nhu cầu.
- Giữ phần chính tập trung vào quyết định và policy.
- Không sao chép logic phức tạp đã được harness thực thi.

Kiểm tra đồng bộ:

- SKILL.md.
- references/herdr.md.
- references/external-models.md.
- Agent definitions.
- Hook messages.
- Harness.
- Các instructions cá nhân liên quan.

Đặc biệt xử lý các quy tắc cũ có thể mâu thuẫn với thiết kế mới:

- Lead tuyệt đối không được đọc project file.
- Mọi multi-step task đều bắt buộc Planner.
- Mọi worker diff đều bắt buộc Reviewer riêng.
- Chỉ một Worker terminal cho mọi trường hợp.
- Model routing cố định theo thứ tự quota.
- Tất cả bước phải chạy tuần tự.

Không chỉ thêm một đoạn instruction mới ở đầu file rồi để toàn bộ quy tắc mâu thuẫn cũ phía sau.

Sửa tận nguồn.

# 19. Giữ lại những hành vi tốt hiện có

Không làm mất các tính năng đang hoạt động tốt, bao gồm:

- flow là entry point.
- Role separation.
- Root cause trước khi sửa bug.
- Acceptance criteria.
- Independent review khi cần.
- Verification bằng bằng chứng.
- Tiếp tục làm đến khi hoàn thành.
- Tự động fallback theo quota.
- Tái sử dụng agent và terminal.
- Handoff qua file.
- Các giới hạn về hành động destructive.
- Các quy tắc giữ nguyên thay đổi của người dùng.
- Không push, merge hoặc deploy khi chưa được yêu cầu.
- Các preference cá nhân về coding và writing.
- Các workflow khác ngoài Herdr.
- Các chức năng hiện có của Pi, Codex, Antigravity và Copilot.

Không thay đổi config không liên quan chỉ để đồng bộ cho đẹp.

# 20. Kế hoạch triển khai theo thứ tự

Chia thành các phase có thể kiểm chứng độc lập.

Phase 0 — Audit và baseline

- Map hệ thống hiện tại.
- Backup.
- Đọc bản thử nghiệm flow-upgrade.
- Chạy test hiện tại.
- Ghi baseline.
- Xác định dependency và compatibility.

Phase 1 — Routing và giảm overhead

- 5 lane.
- Lead bounded read.
- Dynamic escalation.
- Mini-spec.
- Worker self-check.
- Review policy.
- Loại bỏ instruction mâu thuẫn.

Phase 2 — Execution infrastructure

- Task state.
- Checkpoint.
- Handoff.
- Retry.
- Failure classification.
- Resume.
- Backward-compatible ledger.

Phase 3 — Parallel execution

- Parallel role dispatch.
- Worker ownership.
- Dependency management.
- Stable revision verification.
- Terminal reuse.
- Worktree support.

Phase 4 — Model routing và metrics

- Task-aware model selection.
- Quota fallback.
- Historical performance.
- Dashboard.
- Statistics.
- Optimization suggestions.

Phase 5 — Integration và hardening

- Đồng bộ skill, hook và harness.
- Regression tests.
- End-to-end tests.
- Kiểm tra hành vi trong Herdr.
- Kiểm tra recovery.
- Kiểm tra rollback.
- Cập nhật tài liệu.
- Cài đặt và kích hoạt cấu hình mới.

Mỗi phase hoàn thành phải có kiểm tra phù hợp.

Tiếp tục sang phase tiếp theo mà không chờ tôi xác nhận từng bước, trừ khi gặp quyết định thực sự vượt quyền hoặc có rủi ro không thể xử lý an toàn.

# 21. Test và verification bắt buộc

Bổ sung automated tests phù hợp cho implementation.

Tối thiểu phải kiểm tra các tình huống:

1. Câu hỏi đơn giản không mở agent không cần thiết.
2. Instant cho phép đọc file trong ngân sách.
3. Lead bị chặn khi vượt ngân sách.
4. Budget reset đúng theo user request.
5. Agent message không reset budget.
6. Lead vẫn không tự sửa project code trong Herdr.
7. Fast không bắt buộc Planner.
8. Standard có review theo policy.
9. Fast tự nâng lane khi phát hiện rủi ro.
10. Critical không bị hạ mức kiểm tra.
11. Worker self-check hoạt động.
12. Hai worker độc lập có thể chạy song song.
13. Hai worker có overlapping ownership được xử lý đúng.
14. Dependency chưa hoàn thành không được dispatch sớm.
15. Reviewer và Verifier kiểm tra đúng revision.
16. Report stale được phát hiện.
17. Provider hết quota chuyển fallback.
18. Worker timeout không tạo agent trùng.
19. Repeated failure kích hoạt escalation.
20. Retry budget được thực thi.
21. Task checkpoint có thể resume.
22. Task finish có tính idempotent.
23. Ledger cũ vẫn đọc được.
24. Metrics thiếu dữ liệu không bị tính sai.
25. Nhiều session không ghi đè state của nhau.
26. Worktree không làm mất thay đổi chưa commit.
27. Các lệnh harness cũ tiếp tục hoạt động.
28. Workflow ngoài Herdr không bị regression.
29. Permission gate vẫn hoạt động.
30. Rollback khôi phục cấu hình cũ.

Chạy bộ test hiện có cùng test mới.

Sau unit test, thực hiện integration hoặc smoke test thực tế trong Herdr khi môi trường cho phép.

Sử dụng project thử nghiệm riêng cho các test có thể gây thay đổi code.

Không sử dụng repository quan trọng của tôi làm nơi thử nghiệm destructive.

Phân biệt rõ:

- Automated test passed.
- Mock test passed.
- Static review.
- Real integration verified.
- Not verified.

Không báo end-to-end pass nếu chỉ chạy mock.

Nếu phát hiện lỗi trong quá trình verify, sửa rồi kiểm tra lại.

# 22. Backup, migration và rollback

Trước khi cài đặt:

- Tạo backup có timestamp.
- Ghi manifest file đã thay đổi.
- Bảo toàn permission và executable bit.
- Tôn trọng symlink hiện tại.
- Không đưa secret vào backup không cần thiết.
- Có rollback script hoặc command sử dụng được.

Trong quá trình cài đặt:

- Tránh làm hỏng session đang điều phối công việc.
- Không tự khóa Lead khỏi các thao tác cần thiết.
- Không để hệ thống ở trạng thái nửa cũ nửa mới.
- Nếu update thất bại giữa chừng, phục hồi an toàn.
- Không ghi đè thay đổi mới của người dùng khi rollback.

Kiểm tra migration đối với dữ liệu ledger và state cũ.

Không xóa backup sau khi hoàn thành.

# 23. Tiêu chí nghiệm thu cuối cùng

Công việc chỉ được coi là hoàn thành khi:

- Workflow mới đã được tích hợp vào hệ thống thực tế.
- flow và harness đang sử dụng cùng policy.
- Hook thực thi đúng những giới hạn được thiết kế.
- 5 lane có thể sử dụng.
- Lead bounded read hoạt động.
- Worker self-check được áp dụng.
- Parallel execution có implementation thực tế.
- Task state và recovery hoạt động.
- Retry và fallback có giới hạn.
- Model routing xét đến loại việc và độ khó.
- Ledger và thống kê hoạt động.
- Các chức năng cũ không bị regression nghiêm trọng.
- Có test và bằng chứng kiểm tra.
- Có cơ chế rollback.
- Tôi có thể mở Claude Code trong Herdr rồi giao việc bằng ngôn ngữ tự nhiên như trước.

Không coi việc viết thêm tài liệu mô tả tính năng là đã triển khai tính năng.

Không dùng placeholder, TODO hoặc mock implementation thay cho chức năng production.

Nếu một đề xuất không phù hợp với kiến trúc thực tế, hãy tự điều chỉnh bằng giải pháp đơn giản hơn đạt cùng mục tiêu và giải thích quyết định đó.

# 24. Cách làm việc trong quá trình nâng cấp

Tôi muốn bạn chủ động làm việc.

- Tự điều tra những gì có thể điều tra.
- Tự chọn agent phù hợp.
- Tự viết kế hoạch và tiêu chí nghiệm thu.
- Tự triển khai.
- Tự review.
- Tự sửa lỗi.
- Tự verify.
- Tự cập nhật những tài liệu liên quan.
- Không hỏi tôi các quyết định kỹ thuật thông thường.
- Không dừng sau mỗi phase để xin phép tiếp tục.
- Không tự giới hạn công việc ở những thay đổi dễ làm nhất.
- Không tạo thêm agent, dependency hoặc framework nếu không có lợi ích cụ thể.
- Nếu gặp blocker, tiếp tục các phần độc lập còn làm được.
- Chỉ dừng khi hoàn thành hoặc có blocker thực sự cần tôi xử lý.

Ưu tiên tận dụng hệ thống hiện có và giữ implementation dễ bảo trì.

# 25. Báo cáo sau khi hoàn thành

Cuối cùng trả cho tôi một báo cáo bằng tiếng Việt gồm:

1. Kiến trúc workflow trước và sau.
2. Những bottleneck thực tế đã phát hiện.
3. Những thay đổi đã triển khai.
4. Những file đã chỉnh sửa.
5. Các lệnh harness mới.
6. Cách 5 lane hoạt động.
7. Cách chọn model.
8. Cách parallel execution hoạt động.
9. Cách resume task khi session bị gián đoạn.
10. Cách xem metrics.
11. Kết quả automated tests và integration tests.
12. Những phần chưa kiểm chứng được.
13. Những quyết định khác với đề xuất ban đầu và lý do.
14. Đường dẫn backup và lệnh rollback.
15. Tôi có cần restart Claude Code hoặc Herdr hay không.

Kèm một sơ đồ workflow cuối cùng và một số ví dụ giao việc thực tế để tôi hình dung hệ thống sẽ phản ứng như thế nào.

Không tuyên bố tiết kiệm bao nhiêu phần trăm token hoặc thời gian khi chưa có benchmark thực tế.

Hãy bắt đầu bằng việc audit hệ thống hiện tại, sau đó triển khai toàn bộ các phase đến khi hoàn thành.