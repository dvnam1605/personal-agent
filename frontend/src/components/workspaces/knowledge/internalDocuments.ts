export interface InternalDoc {
  id: string
  code: string
  title: string
  category: 'policy' | 'finance' | 'hr' | 'tech'
  categoryLabel: string
  effectiveDate: string
  authority: string
  summary: string
  pages: number
  samplePrompt: string
}

/**
 * Sample catalogue shown in the knowledge workspace. Every entry is invented (a fictional
 * company, "Sao Mai"), so the repository carries no real document. The list is hard-coded: a
 * deployment replaces it with the documents it has ingested, otherwise a card's search and
 * summary buttons find no evidence in the corpus.
 */
export const INTERNAL_DOCUMENTS: InternalDoc[] = [
  {
    id: 'doc-01',
    code: '01/QĐ-SM',
    title: 'Quy chế làm việc của Công ty',
    category: 'policy',
    categoryLabel: 'Quy chế & Chỉ đạo',
    effectiveDate: '05/01/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Nguyên tắc làm việc, chế độ họp, phân công trách nhiệm giữa các phòng ban và quy định phát ngôn.',
    pages: 18,
    samplePrompt: 'Tóm tắt nội dung Quyết định 01 về Quy chế làm việc của Công ty',
  },
  {
    id: 'doc-02',
    code: '07/QĐ-SM',
    title: 'Quy chế văn thư, lưu trữ và chữ ký số',
    category: 'policy',
    categoryLabel: 'Quy chế & Chỉ đạo',
    effectiveDate: '20/02/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Quản lý văn bản đi và đến, con dấu, chữ ký số và thời hạn lưu trữ hồ sơ.',
    pages: 22,
    samplePrompt: 'Tóm tắt nội dung Quyết định 07 về Quy chế văn thư, lưu trữ và chữ ký số',
  },
  {
    id: 'doc-03',
    code: '15/CT-SM',
    title: 'Chỉ thị về bảo mật thông tin nội bộ',
    category: 'policy',
    categoryLabel: 'Quy chế & Chỉ đạo',
    effectiveDate: '10/03/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Phân loại thông tin, trách nhiệm bảo mật của nhân viên và xử lý khi lộ lọt dữ liệu.',
    pages: 4,
    samplePrompt: 'Tóm tắt nội dung Chỉ thị 15 về bảo mật thông tin nội bộ',
  },
  {
    id: 'doc-04',
    code: '12/QĐ-SM',
    title: 'Quy chế công tác phí',
    category: 'finance',
    categoryLabel: 'Tài chính & Dự toán',
    effectiveDate: '15/01/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Định mức phụ cấp lưu trú, tiền thuê phòng nghỉ, phương tiện đi lại và hồ sơ thanh toán.',
    pages: 9,
    samplePrompt: 'Tóm tắt nội dung Quyết định 12 về Quy chế công tác phí',
  },
  {
    id: 'doc-05',
    code: '23/QĐ-SM',
    title: 'Dự toán chi phí hoạt động năm 2026',
    category: 'finance',
    categoryLabel: 'Tài chính & Dự toán',
    effectiveDate: '28/01/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Phê duyệt dự toán chi phí hoạt động của các phòng ban năm 2026.',
    pages: 6,
    samplePrompt: 'Tóm tắt nội dung Quyết định 23 về dự toán chi phí hoạt động năm 2026',
  },
  {
    id: 'doc-06',
    code: '31/QĐ-SM',
    title: 'Chương trình tiết kiệm, chống lãng phí năm 2026',
    category: 'finance',
    categoryLabel: 'Tài chính & Dự toán',
    effectiveDate: '12/02/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Mục tiêu tiết kiệm chi thường xuyên, điện năng, văn phòng phẩm và chế độ báo cáo quý.',
    pages: 7,
    samplePrompt: 'Tóm tắt nội dung Quyết định 31 về chương trình tiết kiệm, chống lãng phí năm 2026',
  },
  {
    id: 'doc-07',
    code: '40/QĐ-SM',
    title: 'Quy chế tuyển dụng nhân sự',
    category: 'hr',
    categoryLabel: 'Nhân sự & Đào tạo',
    effectiveDate: '02/03/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Quy trình đề xuất, đăng tuyển, phỏng vấn, thử việc và ký hợp đồng lao động.',
    pages: 11,
    samplePrompt: 'Tóm tắt nội dung Quyết định 40 về Quy chế tuyển dụng nhân sự',
  },
  {
    id: 'doc-08',
    code: '44/QĐ-SM',
    title: 'Quy chế thi đua, khen thưởng',
    category: 'hr',
    categoryLabel: 'Nhân sự & Đào tạo',
    effectiveDate: '18/03/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Danh hiệu thi đua, tiêu chuẩn xét tặng, mức thưởng và hội đồng thi đua khen thưởng.',
    pages: 13,
    samplePrompt: 'Tóm tắt nội dung Quyết định 44 về Quy chế thi đua, khen thưởng',
  },
  {
    id: 'doc-09',
    code: '52/QĐ-SM',
    title: 'Kế hoạch đào tạo nội bộ năm 2026',
    category: 'hr',
    categoryLabel: 'Nhân sự & Đào tạo',
    effectiveDate: '25/03/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Các khoá đào tạo kỹ năng, đối tượng tham dự, kinh phí và cách đánh giá sau đào tạo.',
    pages: 5,
    samplePrompt: 'Tóm tắt nội dung Quyết định 52 về kế hoạch đào tạo nội bộ năm 2026',
  },
  {
    id: 'doc-10',
    code: '58/QĐ-SM',
    title: 'Quy định nghỉ phép và làm việc từ xa',
    category: 'hr',
    categoryLabel: 'Nhân sự & Đào tạo',
    effectiveDate: '08/04/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Số ngày phép, thủ tục xin nghỉ, điều kiện và lịch đăng ký làm việc từ xa.',
    pages: 6,
    samplePrompt: 'Tóm tắt nội dung Quyết định 58 về nghỉ phép và làm việc từ xa',
  },
  {
    id: 'doc-11',
    code: '63/QĐ-SM',
    title: 'Quy định sử dụng hệ thống công nghệ thông tin',
    category: 'tech',
    categoryLabel: 'Công nghệ & Hạ tầng',
    effectiveDate: '14/04/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Cấp phát tài khoản, mật khẩu, thiết bị cá nhân và phần mềm được phép cài đặt.',
    pages: 10,
    samplePrompt: 'Tóm tắt nội dung Quyết định 63 về sử dụng hệ thống công nghệ thông tin',
  },
  {
    id: 'doc-12',
    code: '70/QĐ-SM',
    title: 'Kế hoạch chuyển đổi số giai đoạn 2026–2028',
    category: 'tech',
    categoryLabel: 'Công nghệ & Hạ tầng',
    effectiveDate: '22/04/2026',
    authority: 'Tổng Giám đốc Công ty Sao Mai',
    summary:
      'Lộ trình số hoá quy trình, hạ tầng dữ liệu dùng chung và các chỉ tiêu theo từng năm.',
    pages: 15,
    samplePrompt: 'Tóm tắt nội dung Quyết định 70 về kế hoạch chuyển đổi số giai đoạn 2026–2028',
  },
]
