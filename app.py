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
            inbody_ws = sh.add_worksheet(title="inbody_logs", rows=1000, cols=10)
        if not inbody_ws.row_values(1):
            inbody_ws.append_row([
                "timestamp", "user_id", "weight_kg", "skeletal_muscle_kg",
                "body_fat_kg", "body_fat_pct", "bmr_kcal", "coaching_feedback"
            ])
            
        return meal_ws, inbody_ws, None
    except Exception as e:
        return None, None, str(e)

meal_ws, inbody_ws, sheet_error = get_gsheet_worksheets()

# 4. 반감기(5일) 기반 체내 약물 잔존량 계산
def calculate_active_level(dose_mg: float, days_elapsed: float, weeks_on_dose: int = 4) -> tuple[float, str, str]:
    half_life = 5.0
    total_remaining = 0.0
    for w in range(weeks_on_dose):
        t = days_elapsed + (w * 7.0)
        if t >= 0:
            total_remaining += dose_mg * (0.5 ** (t / half_life))
            
    if days_elapsed <= 3:
        phase = "1~3일 차 (약효 피크 · 위 배출 지연기)"
        guide = "소화 속도가 가장 느린 시기입니다. 기름진 음식·과식을 피하고 흡수 빠른 액상/단백질 위주로 소량씩 드세요."
    elif days_elapsed <= 5:
        phase = "4~5일 차 (약효 안정 · 집중 감량기)"
        guide = "컨디션이 가장 안정적인 골든타임입니다. 단백질 목표량을 채우면서 근력 운동 볼륨을 확보하세요."
    else:
        phase = "6~7일 차 (약효 감쇠 · 가짜 식욕 반등기)"
        guide = "혈중 농도가 떨어지며 식욕이 올라올 수 있습니다. 정제 탄수화물 대신 식이섬유와 단백질로 포만감을 먼저 채우세요."
        
    return round(total_remaining, 2), phase, guide

# 5. 통합 AI 응답 스키마 (default 제거로 API 호환성 확보)
class UnifiedAnalysisResult(BaseModel):
    image_type: str = Field(description="이미지 유형 판별: 음식/음료/영양제 사진이면 'MEAL', 인바디 앱 캡처나 체성분 결과지 사진이면 'INBODY' 반환")
    
    # 식단 분석용 필드
    foods_detected: list[str] = Field(description="MEAL인 경우 인식된 음식명과 추정 중량 리스트, INBODY면 빈 리스트 []")
    calories: int = Field(description="MEAL인 경우 총 추정 칼로리 (kcal), INBODY면 0")
    protein_g: float = Field(description="MEAL인 경우 추정 단백질 (g), INBODY면 0.0")
    carbs_g: float = Field(description="MEAL인 경우 추정 탄수화물 (g), INBODY면 0.0")
    fat_g: float = Field(description="MEAL인 경우 추정 지방 (g), INBODY면 0.0")
    gi_burden: str = Field(description="MEAL인 경우 위장 부담도: 낮음, 보통, 높음 중 택1, INBODY면 '낮음'")
    
    # 인바디 분석용 필드
    weight_kg: float = Field(description="INBODY인 경우 추출된 체중 (kg), MEAL이면 0.0")
    skeletal_muscle_kg: float = Field(description="INBODY인 경우 추출된 골격근량 (kg), MEAL이면 0.0")
    body_
