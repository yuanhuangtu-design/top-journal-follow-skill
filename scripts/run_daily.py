#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
顶刊文献日报生成器（GitHub Actions 每日运行）
============================================
流程：
  1. 计算北京日期：日报日期 = 今天，目标 PubMed EDAT = 昨天
  2. 组A（高影响力期刊 × Epilepsy）+ 组B1/B2（癫痫专科/神经科学 × Epilepsy）+ 组C（脑电方法学）检索
  3. 合并 → 按 PMID 全局去重
  4. 相关性打分 → 优先级分级（必读 / 推荐 / 浏览）
  5. 标题与摘要中英翻译（直接调用MyMemory API，失败自动重试+二次补翻）
  6. 生成结构化日报 JSON + 独立 HTML 日报
  7. 写入 Notion（提供 NOTION_TOKEN / NOTION_PARENT_PAGE_ID 时）
  8. 写入飞书多维表格（提供 FEISHU_APP_ID / FEISHU_APP_SECRET / FEISHU_APP_TOKEN 时）

用法:
    python scripts/run_daily.py
环境变量:
    NOTION_TOKEN             Notion 集成 token（可选，缺省则跳过 Notion 写入）
    NOTION_PARENT_PAGE_ID    目标父页面 ID（可选）
    NOTION_PARENT_TYPE       page 或 database（默认 page）
    FEISHU_APP_ID            飞书自建应用 App ID（可选）
    FEISHU_APP_SECRET        飞书自建应用 App Secret（可选）
    FEISHU_APP_TOKEN         飞书多维表格 app_token（可选）
    FEISHU_TABLE_ID          飞书实际文献数据表 table_id（同步时必填）
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timedelta
from title_translations import prepare_titles
from journal_rankings import enrich_report, load_catalog
from paper_classification import enrich_classifications
from review_selection import select_group, mark_synced
from retrieval_policy import load_progress, save_progress, coverage_window, group_query, advance_progress, remember_attempt

TRANSLATION_QUOTA_EXHAUSTED = False

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, "config", "daily_config.json")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")
NOTION_API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"


def beijing_today():
    from datetime import timezone
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date()


def run_search(query, journals, outdir, max_results, retries=3):
    os.makedirs(outdir, exist_ok=True)
    cmd = [sys.executable, os.path.join(BASE_DIR, "scripts", "literature_search.py"),
           "--query", query, "--journals", journals, "--max", str(max_results), "--output", outdir]
    for attempt in range(1, retries + 1):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            print('[ERROR] PubMed group timed out', file=sys.stderr)
            continue
        if proc.stdout: print(proc.stdout)
        api_warning = "WARNING" in (proc.stderr or "")
        if proc.returncode == 0 and not api_warning:
            latest = os.path.join(outdir, "search_results_latest.json")
            if os.path.exists(latest):
                with open(latest, "r", encoding="utf-8") as f:
                    result = json.load(f)
                if result.get('meta', {}).get('query_raw') == query:
                    return result
        else:
            if api_warning: print("[WARN] PubMed API请求异常", file=sys.stderr)
            print(proc.stderr, file=sys.stderr)
        if attempt < retries:
            print(f"[RETRY] {attempt*10}秒后重试（{attempt+1}/{retries}）")
            time.sleep(attempt * 10)
    return None


def refetch_missing_abstracts(papers):
    import xml.etree.ElementTree as ET
    for p in papers:
        if p.get("abstract") or p.get('abstract_status') == 'not_provided': continue
        for _ in range(2):
            url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pubmed&id={p['pmid']}&retmode=xml&rettype=abstract"
            req = urllib.request.Request(url, headers={"User-Agent": "TopJournalSkill/2.0"})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp: xml_text = resp.read().decode("utf-8")
                root = ET.fromstring(xml_text)
                parts = []
                for at in root.iter("AbstractText"):
                    label = at.get("Label", ""); text = (at.text or "")
                    for child in at:
                        if child.text: text += " " + child.text
                        if child.tail: text += " " + child.tail
                    parts.append((f"{label}: {text.strip()}" if label else text.strip()))
                if parts: p["abstract"] = "\n".join(parts); break
            except Exception: time.sleep(1.5)
    return papers


def merge_dedupe(groups):
    by_pmid = {}
    for gname, res in groups.items():
        if not res: continue
        for paper in res.get("papers", []):
            pmid = str(paper.get("pmid", "")).strip()
            if not pmid: continue
            if pmid not in by_pmid:
                paper["_hit_groups"] = []; paper["_group_count"] = 0; by_pmid[pmid] = paper
            by_pmid[pmid]["_hit_groups"].append(gname)
            by_pmid[pmid]["_group_count"] = len(by_pmid[pmid]["_hit_groups"])
    return list(by_pmid.values())


def relevance_score(paper, boost_words):
    title = (paper.get("title") or "").lower(); abstract = (paper.get("abstract") or "").lower()
    text = title + " " + abstract; score = 0; hits = []
    for w in boost_words:
        c = text.count(w.lower())
        if c: score += c; hits.append(w)
    for w in ("epilepsy", "seizure", "seizures", "epileptic"):
        if w in title: score += 5
    return score, hits


def grade_paper(score):
    if score >= 3: return "推荐"
    return "浏览"


def translate_text(text, target="zh-CN", retries=3):
    global TRANSLATION_QUOTA_EXHAUSTED
    if TRANSLATION_QUOTA_EXHAUSTED: return ""
    if not text or len(text.strip()) < 5: return text
    for attempt in range(retries + 1):
        try:
            chunks = [text[i:i+450] for i in range(0, len(text), 450)]
            parts = []
            for chunk in chunks:
                params = urllib.parse.urlencode({"q": chunk, "langpair": "en|zh-CN"})
                url = f"https://api.mymemory.translated.net/get?{params}"
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                if data.get('quotaFinished') or data.get('responseStatus') in (403, 429) or 'USED ALL AVAILABLE FREE TRANSLATIONS' in str(data.get('responseDetails', '')).upper():
                    TRANSLATION_QUOTA_EXHAUSTED = True
                    print('[TRANSLATION-QUOTA] 翻译额度已耗尽，缺失标题保留到下次重试。')
                    return ''
                if data.get("responseStatus") == 200:
                    translated = data["responseData"]["translatedText"]
                    if translated and len(translated) > 2: parts.append(translated)
                    else: parts.append(chunk)
                else: parts.append(chunk)
                time.sleep(0.8)
            result = "\n".join(parts)
            chinese = len(re.findall(r"[\u4e00-\u9fff]", result))
            if chinese / max(len(result), 1) > 0.15: return result
            elif attempt < retries: time.sleep(3); continue
            else: return ""  # 重试耗尽仍不合格：返回空，避免把英文原文写进中文字段
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                TRANSLATION_QUOTA_EXHAUSTED = True
                return ''
            if attempt < retries: time.sleep(3); continue
            return ''
        except Exception:
            if attempt < retries: time.sleep(3); continue
            return ""  # 异常重试耗尽：返回空，避免污染中文字段
    return ""


def is_translation_good(original, translated):
    if not original or not translated: return False
    if translated == original: return False
    chinese = len(re.findall(r"[\u4e00-\u9fff]", translated))
    return chinese / max(len(translated), 1) > 0.15


def is_chinese_text(text, min_ratio=0.15):
    """判断文本是否为合格中文（用于写入飞书中文字段前的防御性校验）"""
    if not text: return False
    chinese = len(re.findall(r"[\u4e00-\u9fff]", text))
    return chinese / max(len(text), 1) > min_ratio


def translate_with_timeout(text, timeout=60):
    import concurrent.futures
    if not text or len(text.strip()) < 5: return text
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        future = ex.submit(translate_text, text)
        try: return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError: return ""  # 超时返回空，避免英文原文污染中文字段


def build_report(groups, papers, config, report_date, edat_date, windows=None):
    meta = {"report_date": str(report_date), "target_edat": str(edat_date), "pipeline": "PubMed E-utilities",
            "source": "NCBI PubMed（GitHub Actions 定时抓取）", "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "strategy_version": config.get('strategy_version', ''), "priority_note": "自动相关度仅作推荐；必读由读者判断"}
    group_records = []
    for gname, res in groups.items():
        label = config["group_labels"].get(gname, gname)
        bounds = windows.get(gname) if windows else None
        interval = {'edat_start': str(bounds[0]), 'edat_end': str(bounds[1])} if bounds else {}
        if not res:
            group_records.append({"group": gname, "label": label, "count": 0, "pmids": [], "status": "failed", **interval}); continue
        pmids = [p.get("pmid") for p in res.get("papers", [])]
        group_records.append({"group": gname, "label": label, "count": res.get("retrieved", 0),
                              "total": res.get("total_results", 0), "pmids": pmids,
                              "status": "ok" if res.get('complete') is True else "partial", **interval,
                              "query": res.get('meta', {}).get('query_pubmed', '')})
        if res.get('ranking_selection'):
            group_records[-1]['ranking_selection'] = res['ranking_selection']
    paper_list = []
    for idx, p in enumerate(papers, 1):
        score, hits = relevance_score(p, config["relevance_boost_words"])
        paper_list.append({"index": idx, "pmid": p.get("pmid", ""), "title": p.get("title", ""),
            "title_zh": p.get("_title_zh", ""), "journal": p.get("journal", ""), "iso_journal": p.get("iso_journal", ""),
            "authors": p.get("authors", []), "pubdate": p.get("pubdate", ""), "doi": p.get("doi", ""),
            "issns": p.get('issns', []), "first_seen": p.get('first_seen', str(report_date)),
            "url": p.get("url", ""), "abstract": p.get("abstract", ""), "abstract_zh": p.get("_abstract_zh", ""),
            "hit_groups": p.get("_hit_groups", []), "group_count": p.get("_group_count", 0),
            "relevance_score": score, "relevance_hits": hits[:8], "priority": grade_paper(score),
            "publication_types": p.get('publication_types', []), "publication_label": p.get('publication_label', '待核对'),
            "abstract_status": p.get('abstract_status', 'unknown'), "related_articles": p.get('related_articles', [])})
    meta['search_complete'] = all(g['status'] == 'ok' for g in group_records)
    return enrich_classifications(enrich_report({"meta": meta, "group_records": group_records, "dedup_total": len(papers), "papers": paper_list}))

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>顶刊文献日报｜{{REPORT_DATE}}</title>
<style>*{margin:0;padding:0;box-sizing:border-box}body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;background:#f4f6f9;color:#1a1a2e;line-height:1.65}.header{background:linear-gradient(135deg,#1a1a2e,#0f3460);color:#fff;padding:1.8rem 2rem 1.4rem}.header h1{font-size:1.5rem}.header .sub{opacity:.85;font-size:.95rem;margin-top:.3rem}.meta{margin-top:1rem;display:flex;gap:.6rem;flex-wrap:wrap}.meta span{background:rgba(255,255,255,.12);padding:.25rem .8rem;border-radius:20px;font-size:.8rem}.container{max-width:960px;margin:0 auto;padding:1.2rem 1.5rem}.card{background:#fff;border-radius:10px;padding:1.2rem 1.4rem;margin-bottom:1.2rem;box-shadow:0 1px 5px rgba(0,0,0,.06)}.card h2{font-size:1.05rem;border-bottom:2px solid #eef1f5;padding-bottom:.5rem;margin-bottom:.8rem;color:#0f3460}table{width:100%;border-collapse:collapse;font-size:.85rem}th{background:#1a2a4a;color:#fff;padding:.45rem .6rem;text-align:left}td{padding:.45rem .6rem;border-bottom:1px solid #eef1f5}.paper{border:1px solid #e6eaf0;border-left:4px solid #0f3460;border-radius:8px;padding:1rem 1.1rem;margin-bottom:1rem;background:#fff}.paper .p-title{font-weight:700;font-size:.98rem}.paper .p-title-zh{color:#0f3460;margin:.3rem 0 .5rem;font-size:.92rem}.paper .p-meta{font-size:.8rem;color:#555;margin-bottom:.6rem;word-break:break-all}.paper .p-abs{font-size:.85rem;color:#333;margin-bottom:.5rem}.paper .p-abs-zh{font-size:.85rem;color:#0f3460}.badge{display:inline-block;padding:.1rem .55rem;border-radius:12px;font-size:.72rem;font-weight:600;color:#fff;margin-left:.4rem}.badge-must{background:#c0392b}.badge-rec{background:#e67e22}.badge-browse{background:#7f8c8d}.empty{color:#999;font-size:.9rem;padding:.6rem 0}.footer{text-align:center;padding:1.5rem;color:#999;font-size:.78rem}</style>
</head><body><div class="header"><h1>顶刊文献日报</h1><div class="sub">检索口径：PubMed Entry Date [EDAT]（{{TARGET_EDAT}}）</div>
<div class="meta"><span>日报日期 {{REPORT_DATE}}</span><span>去重后 {{DEDUP_TOTAL}} 篇</span><span>数据来源 {{SOURCE}}</span><span>生成 {{GENERATED_AT}}</span></div></div>
<div class="container"><div class="card"><h2>PubMed 检索记录</h2><table><tr><th>检索</th><th>范围</th><th>状态</th><th>Count</th><th>PMID</th></tr>{{GROUP_ROWS}}</table>
<p style="font-size:.9rem;margin-top:.8rem;"><strong>全局去重后文献数：{{DEDUP_TOTAL}}</strong></p></div>{{PAPER_SECTIONS}}</div>
<div class="footer">由 top-journal-follow-skill + GitHub Actions 自动生成</div></body></html>"""

def esc(s):
    if not s: return ""
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def render_html(report, groups):
    group_rows = []
    for gr in report["group_records"]:
        label = gr["label"]; status = "✓" if gr["status"] == "ok" else "✗"; count = gr.get("count", 0)
        pmid_str = ", ".join(str(x) for x in gr.get("pmids", [])[:15])
        if gr.get("total", 0) > len(gr.get("pmids", [])) and not gr.get('ranking_selection'): pmid_str += " …"
        status_text = {'ok': '完成', 'partial': '未完整获取', 'failed': '失败'}[gr['status']]
        interval = f"<br>{gr.get('edat_start', '')} 至 {gr.get('edat_end', '')}"
        count_text = f"{count} / {gr.get('total', count)}"
        selection = gr.get('ranking_selection')
        if selection:
            count_text = (f"一区 {count} / 检索 {selection['source_total']}<br>"
                          f"非一区 {selection['cas_not_1']}，待核验 {selection['cas_unverified']}"
                          f"，候选补入 {selection['promoted_candidates']}")
        group_rows.append(f"<tr><td>{status}</td><td>{esc(label)}{interval}</td><td>{status_text}</td><td>{count_text}</td><td style='font-size:.75rem;'>{esc(pmid_str) or '无'}</td></tr>")
    sections = []
    for gr in report["group_records"]:
        label = gr["label"]; papers_in_group = [p for p in report["papers"] if gr["group"] in p["hit_groups"]]
        html_papers = []
        for p in papers_in_group:
            badge = f'<span class="badge badge-must">{p["priority"]}</span>' if p["priority"] == "必读" else (f'<span class="badge badge-rec">{p["priority"]}</span>' if p["priority"] == "推荐" else f'<span class="badge badge-browse">{p["priority"]}</span>')
            authors = ", ".join(p["authors"][:4]) + (" et al." if len(p["authors"]) > 4 else "")
            links = f'<a href="{esc(p["url"])}" target="_blank">PubMed</a>' + (f' · <a href="https://doi.org/{esc(p["doi"])}" target="_blank">DOI</a>' if p["doi"] else "")
            meta_html = f"PMID {p['pmid']} · {esc(p['journal'])} · {esc(p['pubdate'])}<br>作者：{esc(authors)}<br>链接：{links}<br>命中检索：{', '.join(report['group_records'][i]['label'] for i, g in enumerate(report['group_records']) if g['group'] in p['hit_groups'])}"
            abs_html = f'<div class="p-abs"><strong>摘要：</strong>{esc(p["abstract"])}</div>' if p["abstract"] else ""
            meta_html += '<br>发表形式：' + esc(p.get('publication_label', '待核对'))
            meta_html += '<br>研究取向（自动）：' + esc(p.get('research_orientation', '待判定'))
            meta_html += '<br>主题标签：' + esc('、'.join(p.get('topic_tags', [])))
            meta_html += '<br>阅读主题：' + esc('、'.join(p.get('reading_topics', [])))
            if p.get('eeg_learning_tags'):
                meta_html += '<br>电生理学习：' + esc('、'.join(p['eeg_learning_tags']))
            meta_html += '<br>中科院分区：' + esc(p.get('cas_partition', '待核验'))
            meta_html += '<br>JCR分区：' + esc(p.get('jcr_quartile', '待核验'))
            if p.get('journal_partition_note'):
                meta_html += '<br>分区补充说明：' + esc(p['journal_partition_note'])
            if p.get('abstract_status') == 'not_provided':
                abs_html = '<div class="p-abs">PubMed 未提供摘要，可查看期刊正文。发表形式不代表是否含原始数据。</div>'
            for related in p.get('related_articles', []):
                if str(related.get('pmid', '')).isdigit():
                    meta_html += f'<br>关联文献（{esc(related.get("relation", ""))}）：<a href="https://pubmed.ncbi.nlm.nih.gov/{related["pmid"]}/">PMID {related["pmid"]}</a>'
            abs_zh_html = f'<div class="p-abs-zh"><strong>中文摘要：</strong>{esc(p["abstract_zh"])}</div>' if p.get("abstract_zh") else ""
            title_zh = f'<div class="p-title-zh">{esc(p["title_zh"])}</div>' if p.get("title_zh") else ""
            html_papers.append(f'<div class="paper"><div class="p-title">{esc(p["title"])}{badge}</div>{title_zh}<div class="p-meta">{meta_html}</div>{abs_html}{abs_zh_html}</div>')
        body = "\n".join(html_papers) if html_papers else '<div class="empty">暂无文献更新</div>'
        sections.append(f'<div class="card"><h2>📄 {esc(label)}（{len(papers_in_group)} 篇）</h2>{body}</div>')
    html = HTML_TEMPLATE.replace("{{REPORT_DATE}}", report["meta"]["report_date"]).replace("{{TARGET_EDAT}}", report["meta"]["target_edat"]).replace("{{DEDUP_TOTAL}}", str(report["dedup_total"])).replace("{{SOURCE}}", esc(report["meta"]["source"])).replace("{{GENERATED_AT}}", esc(report["meta"]["generated_at"])).replace("{{GROUP_ROWS}}", "\n".join(group_rows)).replace("{{PAPER_SECTIONS}}", "\n".join(sections))
    return html

def save_json(report, report_date):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    path = os.path.join(OUTPUT_DIR, f"daily_report_{report_date}.json")
    with open(path, "w", encoding="utf-8") as f: json.dump(report, f, ensure_ascii=False, indent=2)
    latest = os.path.join(OUTPUT_DIR, "daily_report_latest.json")
    with open(latest, "w", encoding="utf-8") as f: json.dump(report, f, ensure_ascii=False, indent=2)
    return path

def save_html(html, report_date):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    path = os.path.join(OUTPUT_DIR, f"daily_report_{report_date}.html")
    with open(path, "w", encoding="utf-8") as f: f.write(html)
    latest = os.path.join(OUTPUT_DIR, "daily_report_latest.html")
    with open(latest, "w", encoding="utf-8") as f: f.write(html)
    return path

def notion_headers(token):
    return {"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION, "Content-Type": "application/json"}

def notion_request(method, path, token, payload=None):
    url = NOTION_API + path; data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=notion_headers(token), method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp: return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e: print(f"[NOTION-ERROR] HTTP {e.code}", file=sys.stderr); return None
    except Exception as e: print(f"[NOTION-ERROR] {e}", file=sys.stderr); return None

def text_block(block_type, content):
    if not content: return None
    return {"object": "block", "type": block_type, block_type: {"rich_text": [{"type": "text", "text": {"content": content[:1950]}}]}}

def build_notion_children(report):
    blocks = []; meta = report["meta"]
    for line in (f"日报日期：{meta['report_date']}", f"目标 PubMed EDAT：{meta['target_edat']}", "检索口径：PubMed Entry Date [EDAT]", f"数据来源：{meta['source']}", '抓取状态：' + ('检索完整' if meta.get('search_complete') else '检索未完整，请检查各组状态')):
        b = text_block("paragraph", line)
        if b: blocks.append(b)
    blocks.append({"object": "block", "type": "heading_2", "heading_2": {"rich_text": [{"type": "text", "text": {"content": "PubMed 检索记录"}}]}})
    for gr in report["group_records"]:
        label = gr["label"]
        if gr["status"] == "ok":
            pmid_str = ", ".join(str(x) for x in gr.get("pmids", [])) if gr.get("pmids") else "无"
            line = f"检索 {gr['group']}：{label} — Count：{gr.get('count', 0)} — PMID：{pmid_str}"
        else: line = f"检索 {gr['group']}：{label} — 失败"
        b = text_block("bulleted_list_item", line)
        if b: blocks.append(b)
    blocks.append({"object": "block", "type": "paragraph", "paragraph": {"rich_text": [{"type": "text", "text": {"content": f"全局去重后文献数：{report['dedup_total']}"}}]}})
    for gr in report["group_records"]:
        label = gr["label"]; papers = [p for p in report["papers"] if gr["group"] in p["hit_groups"]]
        blocks.append({"object": "block", "type": "heading_2", "heading_2": {"rich_text": [{"type": "text", "text": {"content": f"{label}（{len(papers)} 篇）"}}]}})
        if not papers:
            b = text_block("paragraph", "暂无文献更新")
            if b: blocks.append(b)
        for p in papers:
            blocks.append({"object": "block", "type": "heading_3", "heading_3": {"rich_text": [{"type": "text", "text": {"content": f"文献 {p['index']}：{p['title'][:190]}"}}]}})
            for line in ((f"中文标题：{p.get('title_zh')}" if p.get("title_zh") else None), f"PMID：{p['pmid']}", f"期刊：{p['journal']}", f"作者：{'；'.join(p['authors'][:6]) + (' 等' if len(p['authors']) > 6 else '')}", (f"DOI：{p['doi']}" if p.get("doi") else None), f"PubMed：{p['url']}", f"命中检索：{'、'.join(gr['label'] for gr in report['group_records'] if gr['group'] in p['hit_groups'])}", f"优先级：{p['priority']}（相关度得分 {p['relevance_score']}）"):
                if line:
                    b = text_block("bulleted_list_item", line)
                    if b: blocks.append(b)
            for label, key in [('中科院分区', 'cas_partition'), ('JCR分区', 'jcr_quartile'), ('分区补充说明', 'journal_partition_note')]:
                if p.get(key):
                    blocks.append(text_block('bulleted_list_item', label + '：' + p[key]))
            blocks.append(text_block('bulleted_list_item', '研究取向（自动）：' + p.get('research_orientation', '待判定')))
            blocks.append(text_block('bulleted_list_item', '主题标签：' + '、'.join(p.get('topic_tags', []))))
            blocks.append(text_block('bulleted_list_item', '阅读主题：' + '、'.join(p.get('reading_topics', []))))
            if p.get("abstract"):
                b = text_block("paragraph", "英文摘要：" + p["abstract"])
                if b: blocks.append(b)
            if p.get("abstract_zh"):
                b = text_block("paragraph", "中文摘要：" + p["abstract_zh"])
                if b: blocks.append(b)
    return blocks

def write_notion(report):
    token = os.environ.get("NOTION_TOKEN", "").strip(); parent_id = os.environ.get("NOTION_PARENT_PAGE_ID", "").strip()
    if not token or not parent_id: print("[NOTION-SKIP] 未配置Notion，跳过"); return None
    parent_type = os.environ.get("NOTION_PARENT_TYPE", "page").strip()
    children = build_notion_children(report); page_title = f"文献日报｜{report['meta']['report_date']}"
    payload = {"parent": {parent_type: parent_id}, "properties": {"title": {"title": [{"type": "text", "text": {"content": page_title}}]}}, "children": children[:100]}
    created = notion_request("POST", "/pages", token, payload)
    if not created: print("[NOTION-FAIL] 页面创建失败", file=sys.stderr); return None
    page_id = created.get("id", ""); rest = children[100:]
    while rest:
        chunk, rest = rest[:100], rest[100:]
        notion_request("PATCH", f"/blocks/{page_id}/children", token, {"children": chunk})
    print(f"[NOTION-OK] 已创建页面: {page_title}")
    return created.get("url", page_id)

def write_feishu(report):
    """Create missing papers, then verify them; keep failures for the next run."""
    from feishu_sync import sync
    return sync(report)


def candidate_markdown(report, heading='每周文献候选', scope='不限期刊'):
    group = report['group_records'][0]
    lines = [f'# {heading}', '', f"检索范围：{group['edat_start']} 至 {group['edat_end']}（PubMed入库日，{scope}）。",
             '', f"共 {report['dedup_total']} 条；状态：" + ('完整' if report['meta']['search_complete'] else '未完整，请检查任务'),
             '', '这些是待筛选候选，包含近期更新的章节；尚未自动加入飞书待读。', '']
    for index, paper in enumerate(report['papers'], 1):
        title = paper['title'].replace('\n',' ').replace('[', r'\[').replace(']', r'\]')
        lines += [f"{index}. [{title}]({paper['url']})",
                  f"   {paper['journal']} · {paper['pubdate']} · {paper.get('publication_label','待核对')}",
                  f"   中科院分区：{paper.get('cas_partition', '待核验')}",
                  f"   JCR分区：{paper.get('jcr_quartile', '待核验')}"]
        if paper.get('journal_partition_note'):
            lines.append('   分区补充说明：'+paper['journal_partition_note'])
        lines.append('   研究取向（自动）：'+paper.get('research_orientation', '待判定'))
        lines.append('   主题标签：'+'、'.join(paper.get('topic_tags', [])))
        lines.append('   阅读主题：'+'、'.join(paper.get('reading_topics', [])))
        if paper.get('eeg_learning_tags'):
            lines.append('   电生理学习：'+'、'.join(paper['eeg_learning_tags']))
        lines.append('')
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description="顶刊文献日报生成器")
    parser.add_argument("--date", default=None, help="指定日报日期 YYYY-MM-DD")
    parser.add_argument("--no-translate", action="store_true", help="跳过中文翻译")
    parser.add_argument("--config", default=CONFIG_PATH, help="配置文件路径")
    parser.add_argument('--groups', default='', help='仅运行指定组，逗号分隔')
    parser.add_argument('--edat-start', help='补抓的入库起始日期 YYYY-MM-DD')
    parser.add_argument('--edat-end', help='补抓的入库结束日期 YYYY-MM-DD')
    candidate_modes = parser.add_mutually_exclusive_group()
    candidate_modes.add_argument('--candidate-pool', action='store_true', help='生成不限期刊的癫痫周候选')
    candidate_modes.add_argument('--neuroscience-pool', action='store_true', help='生成重点期刊的神经科学周候选')
    args = parser.parse_args()
    load_catalog()
    with open(args.config, "r", encoding="utf-8") as f: config = json.load(f)
    report_date = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else beijing_today()
    edat_date = report_date - timedelta(days=1)
    print(f"[INFO] 日报日期: {report_date}  目标 EDAT: {edat_date}")
    explicit_start = datetime.strptime(args.edat_start, '%Y-%m-%d').date() if args.edat_start else None
    explicit_end = datetime.strptime(args.edat_end, '%Y-%m-%d').date() if args.edat_end else None
    candidate_only = args.candidate_pool or args.neuroscience_pool
    if candidate_only:
        if args.groups or explicit_start or explicit_end:
            parser.error('周候选不能与分组或补抓日期一起使用')
        config['journals'] = {'POOL': ''}
        if args.neuroscience_pool:
            neuroscience = config['weekly_neuroscience']
            journal_query = ' OR '.join(f'"{journal}"[Journal]' for journal in neuroscience['journals'])
            config['group_queries']['POOL'] = journal_query
            config['group_labels']['POOL'] = '神经科学期刊周候选'
        else:
            config['group_queries']['POOL'] = config['group_queries']['A']
            config['group_labels']['POOL'] = '不限期刊主题候选（待筛选）'
        explicit_start, explicit_end = edat_date-timedelta(days=6), edat_date
        args.no_translate = True
    if args.groups:
        selected = args.groups.split(',')
        if any(group not in config['journals'] for group in selected):
            parser.error('未知检索组')
        config['journals'] = {group: config['journals'][group] for group in selected}
    state = load_progress()
    groups, windows = {}, {}
    for gname, journals in config["journals"].items():
        print(f"\n[RUN] 组 {gname} 检索开始")
        begin, end = coverage_window(config, gname, edat_date, state, explicit_start, explicit_end)
        windows[gname] = begin, end
        if not candidate_only:
            save_progress(remember_attempt(state, config, gname, begin))
        print(f'[INFO] EDAT范围: {begin} ~ {end}')
        actual_query = f'({group_query(config, gname)}) AND ("{begin}"[EDAT] : "{end}"[EDAT])'
        groups[gname] = run_search(actual_query, journals, os.path.join(OUTPUT_DIR, f"group_{gname}"), config.get("max_results", 500))
        policy = config.get('group_ranking_filters', {}).get(gname)
        if policy:
            groups[gname] = select_group(groups[gname], gname, policy, str(report_date))
    papers = merge_dedupe(groups); papers = refetch_missing_abstracts(papers)
    print(f"\n[INFO] 合并去重后文献数: {len(papers)}")
    if config.get("translate", True) and not args.no_translate:
        print("[INFO] 优先翻译全部标题，再处理摘要；复用已保存的标题译文。")
        title_diag = prepare_titles(papers, translate_with_timeout)
        translate_failures = []
        for i, p in enumerate(papers, 1):
            print(f"  [{i}/{len(papers)}] PMID {p.get('pmid')} 翻译中...")
            abs_zh = translate_with_timeout(p.get("abstract", ""))
            p["_abstract_zh"] = abs_zh
            abs_bad = p.get("abstract") and not is_translation_good(p.get("abstract"), abs_zh)
            if abs_bad: translate_failures.append(p)
            time.sleep(0.8)
        if translate_failures:
            print(f"[INFO] 第一轮有 {len(translate_failures)} 篇质量不达标，二次补翻...")
            still_failed = []
            for p in translate_failures:
                print(f"  补翻 PMID {p.get('pmid')}...")
                if p.get("abstract") and not is_translation_good(p.get("abstract"), p["_abstract_zh"]): p["_abstract_zh"] = translate_with_timeout(p.get("abstract"))
                time.sleep(1.0)
                abs_bad = p.get("abstract") and not is_translation_good(p.get("abstract"), p["_abstract_zh"])
                if abs_bad: still_failed.append(p.get("pmid"))
            if still_failed: print(f"[WARN] 以下PMID翻译仍失败: {', '.join(still_failed)}")
            else: print("[OK] 二次补翻全部成功")
        else: print("[OK] 第一轮全部翻译成功")
    else:
        for p in papers: p["_title_zh"] = ""; p["_abstract_zh"] = ""
    report = build_report(groups, papers, config, report_date, edat_date, windows)
    if candidate_only:
        report['meta']['candidate_only'] = True
        if args.neuroscience_pool:
            name = 'weekly_neuroscience'
            heading = '每周神经科学候选'
            scope = '、'.join(config['weekly_neuroscience']['journals']).replace('Nat Neurosci', 'Nature Neuroscience')
            report['meta']['source'] = f'NCBI PubMed · {scope}'
        else:
            name = 'weekly_candidates'
            heading = '每周文献候选'
            scope = '不限期刊'
        for extension, content in [('json', json.dumps(report, ensure_ascii=False, indent=2)),
                                   ('html', render_html(report, groups)), ('md', candidate_markdown(report, heading, scope))]:
            path = os.path.join(BASE_DIR, 'reports', f'{name}.{extension}')
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write(content)
        print(f"[CANDIDATES] {report['dedup_total']} 篇，不写入飞书；检索完整: {report['meta']['search_complete']}")
        if not report['meta']['search_complete']:
            sys.exit(1)
        return
    if config.get('translate', True) and not args.no_translate:
        report['meta']['title_translation_diag'] = title_diag
    html = render_html(report, groups); html_path = save_html(html, report_date); print(f"[SUCCESS] HTML: {html_path}")
    page_url = write_notion(report); print(f"[NOTION] 页面: {page_url or '未写入'}")
    feishu_created, feishu_expected, feishu_diag = write_feishu(report)
    report["meta"]["feishu_diag"] = feishu_diag  # 诊断写入报告，随 latest.json 提交回仓库，免登录即可排查
    mark_synced(report)
    print(f"[FEISHU] 写入记录: {feishu_created} / 期望 {feishu_expected}（状态: {feishu_diag.get('status')}）")
    json_path = save_json(report, report_date); print(f"[SUCCESS] JSON: {json_path}")
    save_progress(advance_progress(state, config, report,
        feishu_diag.get('verified') is True and feishu_diag.get('pending', 0) == 0))
    print("\n" + "="*60 + "\n  日报摘要\n" + "="*60)
    print(f"  日期: {report_date} | EDAT: {edat_date} | 去重后: {report['dedup_total']} 篇")
    for gr in report["group_records"]: print(f"  {gr['label']}: {gr.get('count', 0)} 篇 ({gr['status']})")
    for p in report["papers"]: print(f"  · [{p['priority']}] PMID {p['pmid']} — {p['title'][:60]}")
    if not report['meta']['search_complete']:
        print('[SEARCH-INCOMPLETE] 有检索组失败或结果被截断，未推进该组进度。', file=sys.stderr)
        sys.exit(1)
    # 飞书异常（获取token失败/字段失败/批次写入失败/部分失败）-> 非0退出，让 GitHub Actions 标红，
    # 避免"假成功"掩盖问题。未配置（skipped）或确无新文献（empty）不算失败。
    if feishu_diag.get("status") in ("failed", "partial"):
        print(f"[FEISHU-CRITICAL] 飞书写入异常（状态 {feishu_diag.get('status')}，写入 {feishu_created}/{feishu_expected}），本次任务标记失败。", file=sys.stderr)
        sys.exit(1)
    if report['meta'].get('title_translation_diag', {}).get('missing_title_pmids'):
        print('[TRANSLATION-PENDING] 中文标题未齐，已保留重试队列，本次任务标记失败。', file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__": main()
