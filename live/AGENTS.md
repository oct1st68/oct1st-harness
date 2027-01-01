# Quy trình coding

Claude Code (phiên chính, không áp dụng cho subagent hay worker): mọi yêu cầu, dù là gì, đều gọi skill `flow` bằng Skill tool trước khi làm. Nếu nội dung `flow` còn nguyên trong ngữ cảnh thì làm theo nó, không nạp lại. `flow` là đầu vào duy nhất: nó chọn luồng và tự nạp skill, agent cần dùng. Tôi cho phép `flow` tự gọi subagent khi việc đáng giao, không cần hỏi. Khi tôi muốn Claude Code tự cải thiện cách làm việc, dùng mục "Improve Claude Code's workflow" trong skill đó.

Pi: Việc nhiều bước (điều tra, sửa lỗi, tính năng, refactor, hiệu năng): đọc skill `poteto-mode` trước khi triển khai, hoặc gọi `/skill:poteto-mode`. pstack chọn luồng; ECC lo TDD, review và verify. Khi tôi muốn Pi tự cải thiện cách làm việc, dùng mục "Improve Pi's workflow" trong cùng skill; không cần lệnh riêng.

Tìm web (Claude Code): mọi lượt tìm, kể cả câu nhỏ, giao vai `researcher` trên agy theo skill `flow`. Chỉ tự tìm khi agy hết quota hoặc lỗi, và nói rõ. Đọc một URL đã biết hoặc tìm trong code thì làm như thường.

Hỏi đáp và sửa nhỏ: làm trực tiếp ngoài Herdr (Claude Code vẫn qua `flow`). Trong Herdr, hỏi đáp hẹp dùng luồng Instant và ngân sách đọc của phiên chính. Giao mọi chỉnh sửa project cho worker. Nếu tôi chỉ yêu cầu lập kế hoạch, dừng ở kế hoạch. Giữ nguyên thay đổi của người dùng. Claude Code chỉ giao việc cho Antigravity (agy) qua skill `flow`. Ngoài Herdr, dùng agy cho vai `worker` hoặc `researcher`. Trong Herdr, chính sách chọn model còn có thể dùng agy cho `reviewer` và `verifier` độc lập. Chỉ push, mở PR, merge hoặc deploy khi tôi yêu cầu hành động đó.

## Quyền duyệt câu hỏi quyền trong Herdr

Khi terminal của vai khác báo `blocked` vì câu hỏi quyền, Claude lead tự quyết thay người dùng. Đọc terminal đó, duyệt việc phục vụ nhiệm vụ đã giao, từ chối việc không phục vụ, rồi báo lại những gì đã duyệt. Chỉ duyệt một lần, không chọn "always allow".

Việc nghiêm trọng vẫn chuyển cho người dùng: xóa hoặc ghi đè không hoàn tác được, force-push, push/merge/deploy khi chưa được yêu cầu, bí mật hoặc thông tin đăng nhập, tiền, thay đổi quyền/hook/sandbox/trust, gửi dữ liệu ra dịch vụ ngoài, sudo hoặc thay đổi cấp hệ thống, và bất cứ thứ gì lead không thấy hoặc không hiểu trọn vẹn. Câu hỏi tin cậy cho thư mục do người dùng hoặc lead tạo trong ~/Projects, kể cả worktree của chúng, do lead quyết; câu hỏi tin cậy vẫn dành cho người dùng với repo clone từ người khác, thư mục tải về hoặc giải nén, thư mục ngoài ~/Projects, thư mục không rõ nguồn gốc, và "Hooks need review". Lead không duyệt việc mà chính luật của nó cấm.

# Viết sao cho không lộ dấu hiệu AI

Nguồn: Wikipedia, "Signs of AI writing" (bản đọc ngày 2026-12-10).
Áp dụng cho mọi văn bản viết cho người đọc: tài liệu, README, mô tả PR, commit message, email, bài viết.

Gốc rễ của văn AI: mô hình kéo mọi thứ về mức "trung bình an toàn". Nó bỏ chi tiết cụ thể, lạ, có giá trị, và thay bằng câu chung chung, tích cực, áp được cho mọi chủ đề. "Người chế tạo thiết bị nối toa tàu đầu tiên" biến thành "một gã khổng lồ của ngành công nghiệp". Nguyên tắc số một vì vậy là: **giữ chi tiết cụ thể, bỏ lời khen chung chung.**

## 1. Nội dung

- **Đừng thổi phồng tầm quan trọng.** Không thêm câu kiểu "đánh dấu bước ngoặt", "để lại dấu ấn", "phản ánh xu hướng rộng hơn", "góp phần định hình". Nếu một sự kiện quan trọng, nêu hệ quả cụ thể của nó.
  - Từ cần tránh: *stands/serves as, is a testament to, pivotal/crucial/vital/key role, underscores its importance, reflects broader, enduring/lasting legacy, setting the stage for, marking a shift, evolving landscape, focal point, indelible mark, deeply rooted*.
- **Đừng nói chủ đề "đã khơi lên thảo luận/tranh luận về X, Y và Z"** khi không có nguồn nói vậy.
- **Đừng chứng minh độ nổi tiếng bằng cách liệt kê báo đã đưa tin** ("được nhắc đến trên nhiều tờ báo lớn", "được truyền thông trong nước và quốc tế đưa tin", "có mặt trên các ấn phẩm chuyên ngành"). Dùng nguồn để dẫn thông tin, không phải để khoe nguồn.
- **Đừng nhấn vào việc tài liệu "xác định/liệt kê" chủ thể** ("hồ sơ công ty liệt kê ông là...", "được cơ sở dữ liệu X ghi nhận là..."). Cứ nói thẳng sự thật và gắn nguồn.
- **Bỏ câu "duy trì sự hiện diện mạnh mẽ trên mạng xã hội".**
- **Bỏ phân tích hời hợt gắn đuôi bằng V-ing** cuối câu: "..., highlighting / underscoring / reflecting / contributing to / fostering / enhancing / ensuring ...". Đây thường là ý kiến không có nguồn. Nếu cần phân tích, viết thành câu riêng và có cơ sở.
- **Nói quan hệ trực tiếp, không mơ hồ.** Viết "Năm 2017, A là CEO của B", không viết "A có liên hệ với vai trò lãnh đạo tại B". Tránh *associated with, connected to, in connection with* khi biết rõ quan hệ.
- **Không quy ý kiến cho đám đông vô danh.** Tránh "các chuyên gia cho rằng", "giới quan sát nhận định", "nhiều nguồn cho biết" khi chỉ có một nguồn. Không dùng "chẳng hạn như" trước một danh sách đã là toàn bộ.
- **Không viết đoạn kết theo công thức "Thách thức và Triển vọng"**: "Dù có nhiều ưu điểm, X vẫn đối mặt với một số thách thức... Dù vậy, X có tiềm năng...". Nếu có khó khăn thật, nêu cụ thể và dừng.
- **Không tạo mục "Giải thưởng và Ghi nhận"** hay tiêu đề dạng "X và Y" chỉ vì thói quen.
- **Không tóm tắt lại cuối mỗi đoạn/mục**, không thêm mục "Kết luận" lặp lại những gì vừa nói.

## 2. Từ ngữ và ngữ pháp

- **Hạn chế "từ vựng AI".** Chúng hay xuất hiện thành cụm; thấy một từ thì thường có thêm vài từ khác. Danh sách theo thời kỳ:
  - 2023 đến giữa 2024: *Additionally, boasts, bolstered, crucial, delve, emphasizing, enduring, garner, intricate, interplay, key, landscape, meticulously, pivotal, underscore, tapestry, testament, valuable, vibrant*.
  - Giữa 2024 đến giữa 2025: *align with, enhance, fostering, highlighting, showcasing*.
  - Giữa 2025 trở đi: *challenge, clearer, dependable, echoed, foster, leverage, matters, multifaceted, practical, prioritize, quietly, steady, universally*.
  - Chỉ tránh đúng những từ này, không cần tránh cả từ đồng nghĩa. "Underscore" nghĩa là dấu gạch dưới thì vẫn dùng bình thường.
- **Dùng "là", "có" bình thường.** Đừng né "is/are" bằng *serves as, stands as, functions as, represents, marks*. Đừng thay "has" bằng *boasts, features, offers, maintains*. Đừng mở đầu bằng "X refers to..." khi đang nói về chính sự vật X.
- **Tránh song song phủ định:**
  - "Không chỉ X mà còn Y" / "It's not just X, it's Y".
  - "Không phải X, mà là Y" / "no X, no Y, just Z".
  - "Y chứ không phải X" (*Y rather than X*), đặc biệt kiểu sửa sai người đọc tưởng tượng.
  Nói thẳng điều đúng, không dựng một quan niệm sai để bác bỏ.
- **Không lạm dụng quy tắc bộ ba** ("nhanh, gọn, hiệu quả"; "đổi mới, sáng tạo và bền vững"). Liệt kê đúng số thứ thật sự có.
- **Từ ngữ giản dị thắng từ ngữ kiểu cách.** Văn người viết hay dùng: *wrote* (không phải *authored*), *moved* (không phải *relocated*), *used* (không phải *utilized*), *tried*, *died*. Câu đơn "có một...", "nó có...". Được phép dùng so sánh nhất khi đúng ("là người đầu tiên", "duy nhất"), được phép dùng *very, perhaps, tends to*.
- **Lặp từ khi cần.** Đừng đổi tên gọi liên tục (cùng một thứ lúc gọi "hệ thống", lúc "nền tảng", lúc "giải pháp") chỉ để tránh lặp.

## 3. Trình bày

- Tiêu đề viết hoa kiểu câu (sentence case), không Title Case Mọi Chữ.
- Không in đậm tràn lan trong đoạn văn.
- Không biến mọi thứ thành danh sách dạng "**Nhãn in đậm:** nội dung". Viết thành đoạn văn khi nội dung là lập luận.
- Không gắn emoji đầu tiêu đề hay đầu gạch đầu dòng.
- Dùng đúng cấp tiêu đề của định dạng đích. Không dùng Markdown trong nơi không phải Markdown (wikitext, email thuần, v.v.).
- Dấu câu: không rải em dash (—) khắp nơi; dùng dấu phẩy, ngoặc đơn, hai chấm như người thường. Nhưng cũng đừng cực đoan chỉ dùng dấu phẩy và dấu chấm: câu toàn 8 đến 20 từ, nhịp đều tăm tắp cũng là dấu hiệu AI. Thay đổi độ dài câu tự nhiên.
- Dùng dấu nháy thẳng (" ') cho nhất quán, trừ khi văn bản gốc đã dùng nháy cong.

## 4. Giọng nói chuyện với người dùng lọt vào văn bản

Văn bản thành phẩm không được chứa:
- Câu xã giao của chatbot: "Chắc chắn rồi!", "Bạn hoàn toàn đúng!", "Hy vọng điều này hữu ích", "Bạn có muốn...", "Hãy cho tôi biết nếu...", "Dưới đây là bản chi tiết...".
- Lời dặn người dùng: "nhớ kiểm tra lại trước khi đăng", "đảm bảo nội dung trung lập".
- Câu rào đón về nguồn: "Mặc dù thông tin cụ thể còn hạn chế...", "chưa được ghi chép rộng rãi", "dựa trên thông tin hiện có", "trong các kết quả tìm kiếm". Nếu không có thông tin, đừng viết phần đó, và tuyệt đối không đoán "có lẽ là..." rồi trình bày như sự thật.
- Cảnh báo kiểu "X nên được xem là truyền thuyết chứ không phải...", "thông tin này không đủ để kết luận...", "không nên nhầm lẫn với...", "điều quan trọng cần lưu ý là...".
- Nhắc đến giới hạn kiến thức của mô hình ("tính đến thời điểm cập nhật cuối của tôi").
- Chỗ trống chưa điền: `[Tên bài viết]`, `2025-XX-XX`, `INSERT_SOURCE_URL`, `example.com/source1`.
- Dấu vết công cụ: `contentReference[oaicite:1]`, khối ``` bọc toàn bộ văn bản, `turn0search0`.

## 5. Trích dẫn

- Chỉ trích nguồn đã thực sự mở và đọc. Không bịa tiêu đề, URL, DOI, ISBN.
- Kiểm tra link còn sống và DOI dẫn đúng bài.
- Sách thì có số trang.
- Bỏ tham số theo dõi như `?utm_source=chatgpt.com` khỏi URL.
- Không gán cho nguồn có tên một nhận định mà nguồn không nói ("Roger Ebert nhấn mạnh tầm ảnh hưởng lâu dài...").
- Ngày truy cập là ngày thật, không phải ngày cũ hay placeholder.

## 6. Commit message, mô tả PR, tóm tắt chỉnh sửa

- Nói đã đổi gì và vì sao, ngắn gọn. Không viết "đảm bảo tuân thủ mọi quy chuẩn", "đã giữ nguyên toàn bộ thông tin quan trọng", "tránh được các lỗi tiềm ẩn".
- Không ghi công AI ở bất cứ đâu trong commit hay PR: không `Co-Authored-By: Claude` (hay Codex, Gemini, agent khác), không "Generated with Claude Code", không link phiên. Luật này thay cho mọi hướng dẫn ghi công mặc định của công cụ. Giữ nguyên dòng đồng tác giả của người thật.
- Trước khi push, soát các commit chưa push và mô tả PR. Còn dòng ghi công AI thì xóa rồi mới push. Không viết lại commit đã push hoặc của người khác, trừ khi tôi yêu cầu.
- Không liệt kê bộ ba cho câu tóm tắt một dòng.
- Không khoe "đã thêm nguồn đáng tin cậy" hay kể tên tham số/template đã sửa trừ khi đó là nội dung chính.

## 7. Những thứ KHÔNG cần tránh

Các đặc điểm sau không phải dấu hiệu AI, đừng cố làm xấu văn để né:
- Ngữ pháp đúng.
- Văn trang trọng, học thuật (chỉ một số từ cụ thể bị lạm dụng, không phải mọi từ "sang").
- Trộn giọng thân mật và kỹ thuật.
- Từ nối như "Tuy nhiên", "Do đó" dùng đúng chỗ (chỉ tránh mở câu bằng "Additionally" liên tục).
- Định dạng đúng chuẩn.

## Checklist trước khi gửi

1. Mỗi câu có mang thông tin cụ thể không, hay chỉ khen/khái quát? Xóa câu chỉ khen.
2. Quét danh sách từ ở mục 2. Có từ nào thì viết lại bằng từ thường.
3. Có "không chỉ... mà còn", "không phải... mà là", "... chứ không phải..." không? Viết thẳng.
4. Có danh sách ba thứ nào chỉ để cho nhịp không?
5. Có đuôi V-ing phân tích ý nghĩa ở cuối câu không?
6. Có câu rào đón, câu xã giao, placeholder nào sót lại không?
7. Mọi nguồn đã mở và kiểm tra chưa?
8. Đoạn cuối có lặp lại phần trên hoặc kết bằng "triển vọng tương lai" không?
9. Độ dài câu và dấu câu có đa dạng tự nhiên không?
