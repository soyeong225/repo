import streamlit as st
import pandas as pd
import requests
import urllib3
import json
import time
import os
from io import BytesIO

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ===============================
# 유틸 함수
# ===============================

def df_to_markdown(df):
    headers = " | ".join(str(c).replace('|', '') for c in df.columns)
    separator = " | ".join(["---"] * len(df.columns))
    rows = []
    for _, row in df.iterrows():
        cleaned_row = [
            str(x).replace('\n', ' ').replace('|', '') if pd.notna(x) else ""
            for x in row.values
        ]
        rows.append(" | ".join(cleaned_row))
    return f"| {headers} |\n| {separator} |\n" + "\n".join([f"| {r} |" for r in rows])


def markdown_to_df(md_str):
    lines = [line.strip() for line in md_str.strip().split('\n') if line.strip() and '|' in line]
    if not lines:
        return pd.DataFrame()

    header_line = lines[0]
    headers = [col.strip() for col in header_line.split('|')][1:-1]

    data = []
    for line in lines[1:]:
        if all(c in ' |-:' for c in line):
            continue
        cols = [col.strip() for col in line.split('|')][1:-1]
        if len(cols) < len(headers):
            cols.extend([''] * (len(headers) - len(cols)))
        elif len(cols) > len(headers):
            cols = cols[:len(headers)]
        data.append(cols)

    return pd.DataFrame(data, columns=headers)


def fetch_publication_types(pmid_list):
    if not pmid_list:
        return {}

    valid_pmids = []
    for p in pmid_list:
        if pd.notna(p):
            p_str = str(p).replace('.0', '').strip()
            if p_str.isdigit():
                valid_pmids.append(p_str)

    if not valid_pmids:
        return {}

    url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
    params = {
        "db": "pubmed",
        "id": ",".join(valid_pmids),
        "rettype": "medline",
        "retmode": "text",
        "email": "slr_classifier@example.com"
    }

    try:
        time.sleep(0.35)
        r = requests.get(url, params=params, timeout=10, verify=False)
        if r.status_code != 200:
            return {}

        records = r.text.strip().split("\n\n")
        pt_dict = {}
        for rec in records:
            pmid = None
            ptypes = []
            for line in rec.splitlines():
                if line.startswith("PMID-"):
                    pmid = line.split("-", 1)[1].strip()
                elif line.startswith("PT  -"):
                    ptypes.append(line.split("-", 1)[1].strip())
            if pmid:
                pt_dict[pmid] = ", ".join(ptypes)
        return pt_dict
    except Exception:
        return {}


def get_gemini_classification(table_markdown, api_key):
    url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-pro:generateContent"

    system_prompt = """너는 SLR 문헌 분류기다.
입력: 사용자가 붙여넣는 표(헤더 포함)
출력: 원본 표에 맨 마지막에 컬럼 4개를 추가한 “표만” 출력
- Group / Category / 1차 스크리닝 / 제외사유
표 이외의 문장 금지."""

    user_message = system_prompt + "\n\n[입력 표]\n" + table_markdown

    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key
    }

    payload = {
        "contents": [{"parts": [{"text": user_message}]}],
        "generationConfig": {"temperature": 0.1}
    }

    r = requests.post(url, headers=headers, data=json.dumps(payload), verify=False)
    if r.status_code != 200:
        return ""

    try:
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    except Exception:
        return ""


# ===============================
# Streamlit App
# ===============================

st.set_page_config(page_title="SLR 문헌 분류기", layout="wide")
st.title("📑 SLR 문헌 분류기")

api_key = st.text_input("Gemini API Key", type="password")
uploaded_file = st.file_uploader(
    "CSV 또는 Excel 파일 업로드",
    type=["csv", "xlsx", "xls"]
)

if uploaded_file is None or not api_key:
    st.stop()

# 파일 읽기
if uploaded_file.name.lower().endswith(".csv"):
    df = pd.read_csv(uploaded_file)
else:
    df = pd.read_excel(uploaded_file)

if df.empty:
    st.error("파일에 데이터가 없습니다.")
    st.stop()

df = df.iloc[:, :11]

# PMID 컬럼 탐색
pmid_col = None
for col in df.columns:
    if str(col).strip().upper() == "PMID":
        pmid_col = col
        break

chunk_size = 5
result_dfs = []

st.write(f"총 {len(df)}행 처리 시작")

progress = st.progress(0.0)

for i in range(0, len(df), chunk_size):
    chunk = df.iloc[i:i + chunk_size].copy()

    if pmid_col:
        pmids = chunk[pmid_col].tolist()
        pt_dict = fetch_publication_types(pmids)
        chunk["Fetched_PT_API"] = [
            pt_dict.get(str(p).replace('.0', '').strip(), "") if pd.notna(p) else ""
            for p in pmids
        ]

    md_table = df_to_markdown(chunk)

    retries = 3
    parsed_df = None
    while retries > 0:
        md_result = get_gemini_classification(md_table, api_key)
        md_result = md_result.replace("```markdown", "").replace("```", "").strip()
        parsed_df = markdown_to_df(md_result)
        if not parsed_df.empty:
            break
        retries -= 1
        time.sleep(2)

    if parsed_df is None or parsed_df.empty:
        chunk["Group"] = "오류"
        chunk["Category"] = "오류"
        result_dfs.append(chunk)
    else:
        result_dfs.append(parsed_df)

    progress.progress(min((i + chunk_size) / len(df), 1.0))
    time.sleep(1)

final_df = pd.concat(result_dfs, ignore_index=True)

# 엑셀로 변환 (메모리)
output = BytesIO()
final_df.to_excel(output, index=False, engine="openpyxl")
output.seek(0)

st.success("처리 완료")

st.download_button(
    label="📥 결과 엑셀 다운로드",
    data=output,
    file_name="판정결과.xlsx",
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)