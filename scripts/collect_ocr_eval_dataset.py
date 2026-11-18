#!/usr/bin/env python3
"""Collect an OCR evaluation dataset from cninfo filings or local PDFs.

Produces four sample groups under ``--out`` (default ``data/eval/ocr_eval_dataset``):

1. ``1_table_screenshots``  rendered financial table pages (+ tilted variants)
2. ``2_decorative_dense``   decoration/rule-heavy pages with must-keep tokens
3. ``3_partial_garbled_pdf`` a PDF with only a FEW garbled-text pages, mixed
                             from real clean pages + real garbled pages
4. ``4_two_column_narrative`` two-column narrative pages + merged PDF

QA fields are left as ``[待填]``; run ``scripts/draft_dataset_qa.py`` to draft
them for review.

    python scripts/collect_ocr_eval_dataset.py --mode cninfo
    python scripts/collect_ocr_eval_dataset.py --mode local --local-dir lenovo
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
from pathlib import Path

import pymupdf as fitz  # avoid the deprecated `fitz` shim
import requests

ROOT = Path(__file__).resolve().parents[1]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
    ),
    "Referer": "http://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
}


def download_cninfo_pdfs(save_dir: str, max_per_query: int = 3) -> list[str]:
    """Download the latest annual / sustainability / ESG reports from cninfo."""
    os.makedirs(save_dir, exist_ok=True)
    url = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
    queries = [
        {"searchkey": "2025年年度报告", "category": "category_ndbg_szsh;"},
        {"searchkey": "可持续发展报告", "category": ""},
        {"searchkey": "ESG报告", "category": ""},
    ]
    downloaded: list[str] = []
    for q in queries:
        payload = {
            "pageNum": 1,
            "pageSize": 15,
            "column": "szse",
            "tabName": "fulltext",
            "searchkey": q["searchkey"],
            "category": q["category"],
            "isHLtitle": "false",
        }
        try:
            resp = requests.post(url, data=payload, headers=HEADERS, timeout=15)
            items = resp.json().get("announcements") or []
        except Exception as exc:  # noqa: BLE001
            print(f"[警告] 检索 {q['searchkey']} 失败: {exc}")
            continue

        count = 0
        for item in items:
            title = re.sub(r"<[^>]+>", "", item.get("announcementTitle", ""))
            if "摘要" in title or "英文" in title or "更正" in title:
                continue
            adj_url = item.get("adjunctUrl", "")
            if not adj_url.lower().endswith(".pdf"):
                continue
            safe_name = re.sub(r'[\\/:*?"<>|]', "_", f"{item.get('secCode', '')}_{title}.pdf")
            out_path = os.path.join(save_dir, safe_name)
            if os.path.exists(out_path) and os.path.getsize(out_path) > 100_000:
                downloaded.append(out_path)
                count += 1
            else:
                pdf_url = f"https://static.cninfo.com.cn/{adj_url}"
                try:
                    r = requests.get(pdf_url, headers=HEADERS, timeout=30)
                    if r.status_code == 200 and len(r.content) > 200_000:
                        with open(out_path, "wb") as f:
                            f.write(r.content)
                        print(f"[已下载] {safe_name} ({len(r.content) // 1024} KB)")
                        downloaded.append(out_path)
                        count += 1
                        time.sleep(0.8)
                except Exception:  # noqa: BLE001
                    continue
            if count >= max_per_query:
                break
    return downloaded


def is_page_garbled(text: str, threshold: float = 0.15) -> bool:
    stripped = "".join(text.split())
    if len(stripped) < 25:
        return False
    bad = sum(
        1
        for ch in stripped
        if ch == "\ufffd" or (0xE000 <= ord(ch) <= 0xF8FF) or ord(ch) < 0x20
    )
    return (bad / len(stripped)) > threshold


def has_period_table(page: fitz.Page) -> tuple[bool, bool]:
    """(is a complex period table, table reaches page bottom)."""
    text = page.get_text("text")
    period_hits = sum(
        1
        for kw in ["本期", "上期", "期末", "期初", "合并", "同比", "营业收入", "资产总计"]
        if kw in text
    )
    if period_hits < 2:
        return False, False
    if hasattr(page, "find_tables"):
        for t in page.find_tables().tables:
            if t.row_count >= 7 and t.col_count >= 4:
                return True, t.bbox[3] > page.rect.height * 0.80
    else:  # very old PyMuPDF
        if len(page.get_drawings()) >= 35 and len(text) > 300:
            return True, False
    return False, False


def is_dense_decorative_page(page: fitz.Page) -> bool:
    drawings = page.get_drawings()
    images = page.get_images()
    text = page.get_text("text").strip()
    if len(drawings) < 45 and not (len(drawings) >= 25 and len(images) >= 2):
        return False
    if not (60 <= len(text) <= 950):
        return False
    return bool(re.search(r"-?\d+(?:,\d{3})*(?:\.\d+)?%?", text))


def extract_must_keep_tokens(text: str) -> list[str]:
    patterns = [
        r"\d{4}[-/年]\d{1,2}(?:[-/月]\d{1,2}日?)?",
        r"-?\d+(?:,\d{3})*(?:\.\d+)?%",
        r"-\d+(?:,\d{3})*(?:\.\d+)?",
        r"\d+(?:,\d{3})+\.\d+",
    ]
    tokens: list[str] = []
    for pat in patterns:
        for m in re.findall(pat, text):
            if m not in tokens:
                tokens.append(m)
    return tokens[:25]


def is_two_column_cn_narrative(page: fitz.Page) -> bool:
    w = page.rect.width
    blocks = [b for b in page.get_text("blocks") if b[6] == 0 and len(b[4].strip()) >= 35]
    left = [b for b in blocks if b[0] < w * 0.42 and (b[2] - b[0]) < w * 0.48]
    right = [b for b in blocks if b[0] > w * 0.48 and (b[2] - b[0]) < w * 0.48]
    if len(left) < 3 or len(right) < 3:
        return False
    full_text = "".join(b[4] for b in left + right)
    cn = len(re.findall(r"[\u4e00-\u9fff]", full_text))
    if cn / max(len(full_text), 1) < 0.55:
        return False
    l_y0, l_y1 = min(b[1] for b in left), max(b[3] for b in left)
    r_y0, r_y1 = min(b[1] for b in right), max(b[3] for b in right)
    return min(l_y1, r_y1) - max(l_y0, r_y0) > page.rect.height * 0.25


def make_tilted_variant(png_path: str, out_path: str, angle: float = 3.5) -> None:
    from PIL import Image

    img = Image.open(png_path).convert("RGB")
    tilted = img.rotate(
        angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(246, 246, 244)
    )
    tilted.save(out_path, format="JPEG", quality=88)


def _clean_pages(doc: fitz.Document, limit: int = 10) -> list[int]:
    return [
        i
        for i in range(len(doc))
        if len(doc[i].get_text().strip()) > 200 and not is_page_garbled(doc[i].get_text())
    ][:limit]


def _find_garbled_source(paths: list[str]) -> tuple[str, int] | None:
    """A PDF that actually contains garbled text-layer pages (for mixing)."""
    best: tuple[str, int] | None = None
    for path in paths:
        try:
            doc = fitz.open(path)
        except Exception:  # noqa: BLE001
            continue
        n = sum(1 for i in range(len(doc)) if is_page_garbled(doc[i].get_text()))
        doc.close()
        if n and (best is None or n > best[1]):
            best = (path, n)
    return best


def build_partial_garbled(pdf_paths: list[str], out_dir: Path, garbled_source: str | None) -> bool:
    """One PDF where only a few pages have a garbled text layer.

    The original approach stripped ToUnicode per font, but fonts are shared by
    almost every page, so the whole document turned garbled. Instead, mix real
    clean pages with real garbled pages and record their positions.
    """
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1) a natural sample (only 1-3 garbled pages) is ideal
    for path in pdf_paths:
        doc = fitz.open(path)
        garbled = [i + 1 for i in range(len(doc)) if is_page_garbled(doc[i].get_text())]
        if 1 <= len(garbled) <= 3 and len(doc) >= 6:
            dst = out_dir / f"natural_partial_garbled_{Path(path).stem[:24]}.pdf"
            doc.save(dst)
            doc.close()
            (out_dir / "ground_truth.json").write_text(
                json.dumps(
                    {"file": str(dst), "total_pages": len(garbled) and 0, "garbled_pages": garbled,
                     "source": "natural"},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            return True
        doc.close()

    # 2) synthesise by mixing clean pages + real garbled pages
    candidates = [garbled_source] if garbled_source else []
    search_roots = [ROOT / "408-main", ROOT / "data" / "corpus", ROOT / "lenovo"]
    for root in search_roots:
        if root.exists():
            candidates.extend(str(p) for p in root.rglob("*.pdf"))
    found = _find_garbled_source([c for c in candidates if c])
    if not found:
        print("[警告] 未找到含乱码文本层的 PDF，无法合成 cat3（可传 --garbled-source）")
        return False
    garbled_path = found[0]

    clean_path = next(
        (p for p in pdf_paths if "年度报告" in Path(p).name or "年报" in Path(p).name),
        pdf_paths[0],
    )
    clean = fitz.open(clean_path)
    garb = fitz.open(garbled_path)
    clean_pages = _clean_pages(clean)
    garbled_pages = [i for i in range(len(garb)) if is_page_garbled(garb[i].get_text())]
    if len(clean_pages) < 10 or len(garbled_pages) < 2:
        clean.close()
        garb.close()
        print("[警告] 干净页或乱码页不足，无法合成 cat3")
        return False

    out = fitz.open()

    def add(doc: fitz.Document, index: int) -> None:
        out.insert_pdf(doc, from_page=index, to_page=index)

    for i in clean_pages[0:3]:  # pages 1-3 clean
        add(clean, i)
    add(garb, garbled_pages[0])  # page 4 garbled
    for i in clean_pages[3:8]:  # pages 5-9 clean
        add(clean, i)
    add(garb, garbled_pages[1])  # page 10 garbled
    for i in clean_pages[8:10]:  # pages 11-12 clean
        add(clean, i)

    dst = out_dir / "mixed_clean_plus_garbled_12p.pdf"
    out.save(dst)
    out.close()
    clean.close()
    garb.close()
    (out_dir / "ground_truth.json").write_text(
        json.dumps(
            {
                "file": str(dst),
                "total_pages": 12,
                "garbled_pages": [4, 10],
                "source": "mixed: real clean pages + real garbled pages",
                "garbled_source": Path(garbled_path).name,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[cat3] 合成局部乱码: {dst.name}，乱码页 [4, 10]")
    return True


def build_datasets(pdf_paths: list[str], out_root: str, garbled_source: str | None = None) -> None:
    root = Path(out_root)
    dirs = {
        "cat1": root / "1_table_screenshots",
        "cat2": root / "2_decorative_dense",
        "cat3": root / "3_partial_garbled_pdf",
        "cat4": root / "4_two_column_narrative",
    }
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)

    cat1: list[dict] = []
    cat2: list[dict] = []
    cat4: list[dict] = []
    cat4_writer = fitz.open()

    for pdf_path in pdf_paths:
        try:
            doc = fitz.open(pdf_path)
        except Exception:  # noqa: BLE001
            continue
        base_name = Path(pdf_path).stem[:24]
        prev_near_bottom = False
        for idx, page in enumerate(doc):
            pno = idx + 1

            if len(cat1) < 15:
                is_tbl, near_bottom = has_period_table(page)
                if is_tbl:
                    sub_types = ["multi_level_header", "period_columns"]
                    if prev_near_bottom:
                        sub_types.append("cross_page_continuation")
                    img_name = f"table_{len(cat1)+1:02d}_{base_name}_p{pno}.png"
                    img_path = dirs["cat1"] / img_name
                    page.get_pixmap(dpi=250).save(img_path)
                    cat1.append({
                        "sample_id": f"table_{len(cat1)+1:02d}",
                        "category": "table_screenshot",
                        "sub_type": sub_types,
                        "file_path": str(img_path),
                        "source_pdf": Path(pdf_path).name,
                        "page_num": pno,
                        "qa_pairs": [{"question": "[待填]", "answer_text": "[待填]",
                                      "metric": "[待填]", "period": "[待填]", "unit": "[待填]"}],
                    })
                    if len(cat1) <= 2:
                        make_tilted_variant(
                            str(img_path),
                            str(img_path.with_name(img_name.replace(".png", "_tilted.jpg"))),
                            angle=3.5 if len(cat1) == 1 else -4.0,
                        )
                    prev_near_bottom = near_bottom
                else:
                    prev_near_bottom = False

            if len(cat2) < 8 and is_dense_decorative_page(page):
                img_name = f"deco_{len(cat2)+1:02d}_{base_name}_p{pno}.png"
                img_path = dirs["cat2"] / img_name
                page.get_pixmap(dpi=250).save(img_path)
                raw_text = page.get_text("text")
                cat2.append({
                    "sample_id": f"deco_{len(cat2)+1:02d}",
                    "file_path": str(img_path),
                    "source_pdf": Path(pdf_path).name,
                    "page_num": pno,
                    "must_keep_tokens": extract_must_keep_tokens(raw_text),
                    "raw_text_preview": raw_text[:300],
                })

            if len(cat4) < 8 and is_two_column_cn_narrative(page):
                cat4_writer.insert_pdf(doc, from_page=idx, to_page=idx)
                preview = dirs["cat4"] / f"twocol_{len(cat4)+1:02d}_p{pno}.png"
                page.get_pixmap(dpi=200).save(preview)
                cat4.append({
                    "sample_id": f"twocol_{len(cat4)+1:02d}",
                    "merged_pdf_page": len(cat4_writer),
                    "source_pdf": Path(pdf_path).name,
                    "source_page_num": pno,
                    "question": "[待填]",
                    "answer_text": "[待填]",
                })
        doc.close()

    (dirs["cat1"] / "qa_benchmark.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in cat1), encoding="utf-8"
    )
    (dirs["cat2"] / "noise_filter_gt.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in cat2), encoding="utf-8"
    )
    if len(cat4_writer) > 0:
        cat4_writer.save(dirs["cat4"] / "two_column_narrative_set.pdf")
    cat4_writer.close()
    (dirs["cat4"] / "qa_benchmark.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in cat4), encoding="utf-8"
    )

    cat3_ok = build_partial_garbled(pdf_paths, dirs["cat3"], garbled_source)

    print("\n=== 数据集收集完成 ===")
    print(f"1. 复杂表格截图: {len(cat1)} 张 -> {dirs['cat1']}")
    print(f"2. 装饰密集页:   {len(cat2)} 页 -> {dirs['cat2']}")
    print(f"3. 局部乱码 PDF: {'已生成' if cat3_ok else '未生成'} -> {dirs['cat3']}")
    print(f"4. 双栏叙述页:   {len(cat4)} 页 -> {dirs['cat4']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--mode", choices=["cninfo", "local"], default="cninfo")
    parser.add_argument("--local-dir", default="./raw_pdfs")
    parser.add_argument("--out", default=str(ROOT / "data" / "eval" / "ocr_eval_dataset"))
    parser.add_argument("--garbled-source", default=None,
                        help="PDF with garbled text-layer pages, used to build cat3")
    args = parser.parse_args()

    if args.mode == "cninfo":
        raw_dir = os.path.join(args.out, "_raw_pdfs")
        pdfs = download_cninfo_pdfs(raw_dir, max_per_query=3)
    else:
        pdfs = [str(p) for p in Path(args.local_dir).rglob("*.pdf")]

    if not pdfs:
        print("未获取到可用 PDF，请检查网络或 --local-dir 路径。")
        return
    build_datasets(pdfs, args.out, args.garbled_source)


if __name__ == "__main__":
    main()
