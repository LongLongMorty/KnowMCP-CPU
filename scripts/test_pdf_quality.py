#!/usr/bin/env python3
"""测试 PDF 文件的文本提取质量

用法：python scripts/test_pdf_quality.py <pdf目录>
"""

import sys
from pathlib import Path

try:
    import pymupdf
except ImportError:
    print("错误：需要安装 pymupdf")
    print("运行：pip install pymupdf")
    sys.exit(1)


def analyze_pdf(path: Path) -> dict:
    """分析单个 PDF 文件"""
    try:
        doc = pymupdf.open(path)
        pages = len(doc)
        chars_total = 0
        pages_with_text = 0
        pages_low_text = 0

        for page in doc:
            text = page.get_text().strip()
            chars = len(text)
            chars_total += chars

            if chars > 20:
                pages_with_text += 1
            elif chars > 0:
                pages_low_text += 1

        doc.close()

        avg_chars = chars_total / pages if pages > 0 else 0

        # 判断质量
        if avg_chars > 100:
            quality = "优秀"
            needs_ocr = False
        elif avg_chars > 20:
            quality = "一般"
            needs_ocr = False
        else:
            quality = "差（需 OCR）"
            needs_ocr = True

        return {
            "path": str(path),
            "pages": pages,
            "chars_total": chars_total,
            "avg_chars": round(avg_chars, 1),
            "pages_with_text": pages_with_text,
            "pages_low_text": pages_low_text,
            "quality": quality,
            "needs_ocr": needs_ocr,
        }
    except Exception as e:
        return {
            "path": str(path),
            "error": str(e),
            "quality": "错误",
            "needs_ocr": None,
        }


def main():
    if len(sys.argv) < 2:
        print("用法：python scripts/test_pdf_quality.py <pdf目录>")
        sys.exit(1)

    root = Path(sys.argv[1])
    if not root.exists():
        print(f"错误：目录不存在 {root}")
        sys.exit(1)

    pdfs = list(root.glob("**/*.pdf"))
    if not pdfs:
        print(f"错误：目录中没有 PDF 文件 {root}")
        sys.exit(1)

    print(f"找到 {len(pdfs)} 个 PDF 文件")
    print()

    results = []
    for pdf in pdfs:
        result = analyze_pdf(pdf)
        results.append(result)
        print(f"[{result['quality']}] {pdf.name}")
        if "error" not in result:
            print(f"  页数: {result['pages']}, 平均字符数: {result['avg_chars']}")
            if result['needs_ocr']:
                print("  ⚠️  建议开启 OCR")
        else:
            print(f"  ❌ {result['error']}")
        print()

    # 统计
    total = len(results)
    need_ocr = sum(1 for r in results if r.get("needs_ocr"))
    errors = sum(1 for r in results if "error" in r)

    print("=" * 60)
    print("汇总统计")
    print("=" * 60)
    print(f"总文件数: {total}")
    print(f"需要 OCR: {need_ocr} ({need_ocr/total*100:.1f}%)")
    print(f"解析错误: {errors}")
    print()

    if need_ocr > 0:
        print("⚠️  建议配置：")
        print("  KNOWMCP_OCR__ENABLED=true")
        print("  KNOWMCP_OCR__MIN_TEXT_CHARS=20")
        print()
        print("⚠️  注意：开启 OCR 会显著降低索引速度（约 5-10x）")
    else:
        print("✅ 所有 PDF 质量良好，不需要开启 OCR")


if __name__ == "__main__":
    main()
