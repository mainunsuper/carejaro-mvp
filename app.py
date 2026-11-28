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

# 2. Secrets 또는 환경변수 로드
api_key = st.secrets.get("GEMINI_API_KEY", os.getenv("GEMINI_API_KEY", ""))
if not api_key:
    api_key = st.sidebar.text_input("Gemini API Key", type="password")
if not api_key:
    st.warning("Gemini API Key가 설정되지 않았습니다.")
    st.stop()

client = genai.Client(api_key=api_key)

# 3. Google Sheets 연결 및 탭 자동 초기화 함수
@st.cache_resource
def get_gsheet_worksheets():
    if "gcp_service_account" not in st.secrets or "SHEET_ID" not in st.secrets:
        return None, None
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
        
    return meal_ws, inbody_ws

meal_ws, inbody_ws = get_gsheet_worksheets()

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

# 5. 통합 AI 응답 스키마 (식단 + 인바디 자동 판별)
class UnifiedAnalysisResult(BaseModel):
    image_type: str = Field(description="이미지 유형 판별: 음식/음료/영양제 사진이면 'MEAL', 인바디 앱 캡처나 체성분 결과지 사진이면 'INBODY' 반환")
    
    # 식단 분석용 필드 (INBODY일 경우 기본값 0 또는 빈 리스트)
    foods_detected: list[str] = Field(default=[], description="MEAL인 경우 인식된 음식명과 추정 중량 리스트")
    calories: int = Field(default=0, description="MEAL인 경우 총 추정 칼로리 (kcal)")
    protein_g: float = Field(default=0.0, description="MEAL인 경우 추정 단백질 (g)")
    carbs_g: float = Field(default=0.0, description="MEAL인 경우 추정 탄수화물 (g)")
    fat_g: float = Field(default=0.0, description="MEAL인 경우 추정 지방 (g)")
    gi_burden: str = Field(default="낮음", description="MEAL인 경우 위장 부담도: 낮음, 보통, 높음 중 택1")
    
    # 인바디 분석용 필드 (MEAL일 경우 기본값 0.0)
    weight_kg: float = Field(default=0.0, description="INBODY인 경우 추출된 체중 (kg)")
    skeletal_muscle_kg: float = Field(default=0.0, description="INBODY인 경우 추출된 골격근량 (kg)")
    body_fat_kg: float = Field(default=0.0, description="INBODY인 경우 추출된 체지방량 (kg)")
    body_fat_pct: float = Field(default=0.0, description="INBODY인 경우 추출된 체지방률 (%)")
    bmr_kcal: int = Field(default=0, description="INBODY인 경우 추출된 기초대사량 (kcal, 없으면 0)")
    
    # 공통 코칭 및 큐레이션 필드
    coaching_feedback: str = Field(description="MEAL이면 주기·부작용 맞춤 식단 피드백, INBODY면 체중 대비 골격근량 유지 평가 및 단백질 목표 제안 (2~3문장)")
    curation_category: str = Field(description="가장 필요한 솔루션 카테고리 코드: WPI_PROTEIN, FIBER_MAGNESIUM, ELECTROLYTE, MEAL_KIT 중 택1")
    curation_reason: str = Field(description="해당 카테고리를 추천하는 영양학적 이유 (1문장)")

CURATION_CATALOG = {
    "WPI_PROTEIN": {
        "title": "소화 부담 없는 WPI 분리유청단백 셰이크 / 고단백 두유",
        "desc": "유당과 지방을 제거해 약효 피크기에도 더부룩함 없이 근손실을 방어합니다.",
        "link": "https://example.com/wpi-protein"
    },
    "FIBER_MAGNESIUM": {
        "title": "차전자피 식이섬유 + 마그네슘 글리시네이트",
        "desc": "GLP-1 특유의 위장 운동 저하로 인한 변비와 복부 팽만감을 부드럽게 완화합니다.",
        "link": "https://example.com/fiber-mag"
    },
    "ELECTROLYTE": {
        "title": "무설탕 전해질(일렉트로라이트) 파우더 + 활성형 멀티비타민",
        "desc": "식사량 급감으로 인한 탈수, 어지럼증, 만성 피로감을 빠르게 회복시킵니다.",
        "link": "https://example.com/electrolyte"
    },
    "MEAL_KIT": {
        "title": "1분 컷 저염 스팀 닭가슴살 & 고단백 식단 도시락",
        "desc": "조리 번거로움 없이 일일 최소 단백질 기준치를 정확하게 채워줍니다.",
        "link": "https://example.com/meal-kit"
    }
}

# --- UI 영역 ---
st.title("💉 케어자로")
st.caption("식단·인바디 사진 한 컷으로 끝내는 GLP-1 맞춤 코치")

user_id = st.sidebar.text_input("사용자 코드 (닉네임)", value="SGH_01")

# Google Sheets에서 최신 인바디 체중 및 이전 골격근량 조회
latest_weight = 8
