import os
import json
from datetime import datetime, date
import streamlit as st
from PIL import Image
from pydantic import BaseModel, Field
from google import genai
from google.genai import types
import gspread
from google.oauth2.service_account import Credentials

# 1. 페이지 설정
st.set_page_config(page_title="케어자로 - GLP-1 식단·인바디·부작용 코치", page_icon="💉", layout="centered")

# 2. Secrets 또는 환경변수 안전 로드
api_key = os.getenv("GEMINI_API_KEY", "")
try:
    if "GEMINI_API_KEY" in st.secrets:
        api_key = st.secrets["GEMINI_API_KEY"]
except Exception:
    pass

if not api_key:
    api_key = st.sidebar.text_input("Gemini API Key", type="password")
if not api_key:
    st.warning("좌측 사이드바에 Gemini API Key를 입력하거나 Secrets에 등록해 주세요.")
    st.stop()

client = genai.Client(api_key=api_key)

# 3. Google Sheets 연결 및 탭 자동 초기화 함수
@st.cache_resource
def get_gsheet_worksheets():
    try:
        if "gcp_service_account" not in st.secrets or "SHEET_ID" not in st.secrets:
            return None, None, "Secrets에 gcp_service_account 또는 SHEET_ID가 등록되지 않았습니다."
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        creds = Credentials.from_service_account_info(dict(st.secrets["gcp_service_account"]), scopes=scopes)
        gc = gspread.authorize(creds)
        sh = gc.open_by_key(st.secrets["SHEET_ID"])
        
        # meal_logs 탭 확인 및 생성
        try:
            meal_ws = sh.worksheet("meal_logs")
        except gspread.WorksheetNotFound:
            meal_ws = sh.add_worksheet(title="meal_logs", rows=1000, cols=15)
        if not meal_ws.row_values(1):
            meal_ws.append_row([
                "timestamp", "user_id", "weight_kg", "dose_mg", "days_elapsed",
                "active_mg", "symptoms", "foods", "calories", "protein_g",
                "carbs_g", "fat_g", "gi_burden", "curation_category"
            ])
            
        # inbody_logs 탭 확인 및 생성
        try:
            inbody_ws = sh.worksheet("inbody_logs")
        except gspread.WorksheetNotFound:
            inbody_ws = sh.add_worksheet(title="inbody_logs", rows=
