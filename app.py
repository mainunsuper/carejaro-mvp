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
st.set_page_config(page_title="케어자로 - GLP-1 식단·부작용 코치", page_icon="💉", layout="centered")

# 2. Secrets 또는 환경변수 로드 (클라우드 배포 시 st.secrets 사용)
api_key = st.secrets.get("GEMINI_API_KEY", os.getenv("GEMINI_API_KEY", ""))
if not api_key:
    api_key = st.sidebar.text_input("Gemini API Key", type="password")
if not api_key:
    st.warning("Gemini API Key가 설정되지 않았습니다.")
    st.stop()

client = genai.Client(api_key=api_key)

# 3. Google Sheets 연결 함수
@st.cache_resource
def get_gsheet_worksheet():
    if "gcp_service_account" not in st.secrets or "SHEET_ID" not in st.secrets:
        return None
    scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
    creds = Credentials.from_service_account_info(dict(st.secrets["gcp_service_account"]), scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(st.secrets["SHEET_ID"])
    ws = sh.worksheet("meal_logs")
    # 첫 행이 비어있으면 헤더 자동 생성
    if not ws.row_values(1):
        ws.append_row([
            "timestamp", "user_id", "weight_kg", "dose_mg", "days_elapsed",
            "active_mg", "symptoms", "foods", "calories", "protein_g",
            "carbs_g", "fat_g", "gi_burden", "curation_category"
        ])
    return ws

worksheet = get_gsheet_worksheet()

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

# 5. 구조화된 AI 응답 스키마
class MealAnalysisResult(BaseModel):
    foods_detected: list[str] = Field(description="사진에서 인식된 음식명과 추정 중량 리스트")
    calories: int = Field(description="총 추정 칼로리 (kcal)")
    protein_g: float = Field(description="추정 단백질 (g)")
    carbs_g: float = Field(description="추정 탄수화물 (g)")
    fat_g: float = Field(description="추정 지방 (g)")
    gi_burden: str = Field(description="위장 부담도: 낮음, 보통, 높음 중 택1")
    coaching_feedback: str = Field(description="현재 투약 경과일과 부작용 상태를 반영한 맞춤형 식단·컨디션 코칭 (2~3문장)")
    curation_category: str = Field(description="가장 필요한 보충제/식단 카테고리 코드: WPI_PROTEIN, FIBER_MAGNESIUM, ELECTROLYTE, MEAL_KIT 중 택1")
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
st.caption("투약 주기와 부작용에 맞춘 AI 식단·근손실 방어 트래커")

# 사용자 식별 닉네임 (추후 베타 테스터 구분용, PII 미수집)
user_id = st.sidebar.text_input("사용자 코드 (닉네임)", value="SGH_01")

with st.expander("⚙️ 내 투약 및 목표 설정", expanded=True):
    col1, col2 = st.columns(2)
    with col1:
        current_weight = st.number_input("현재 체중 (kg)", min_value=40.0, max_value=200.0, value=82.0, step=0.5)
        dose_mg = st.selectbox("현재 투약 용량 (mg)", [2.5, 5.0, 7.5, 10.0, 12.5, 15.0], index=1)
    with col2:
        last_dose_date = st.date_input("최근 주사일", value=date.today())
        weeks_used = st.number_input("해당 용량 유지 주차", min_value=1, max_value=52, value=4)

target_protein = round(current_weight * 1.5)
days_elapsed = max(0, (date.today() - last_dose_date).days)
active_mg, phase_title, phase_guide = calculate_active_level(dose_mg, days_elapsed, weeks_used)

# 오늘 누적 섭취량 계산 (Google Sheets 연동 시)
today_str = datetime.now().strftime("%Y-%m-%d")
today_protein = 0.0
today_calories = 0
if worksheet is not None:
    try:
        records = worksheet.get_all_records()
        for r in records:
            if str(r.get("user_id")) == user_id and str(r.get("timestamp", "")).startswith(today_str):
                today_protein += float(r.get("protein_g", 0))
                today_calories += int(r.get("calories", 0))
    except Exception:
        pass

st.subheader(f"📊 투약 {days_elapsed}일 차 | 추정 체내 농도: {active_mg}mg")
st.info(f"**{phase_title}**\n\n{phase_guide}")

m_top1, m_top2 = st.columns(2)
remain_protein = max(0, round(target_protein - today_protein, 1))
m_top1.metric(label="오늘 누적 단백질 / 목표", value=f"{round(today_protein, 1)}g / {target_protein}g", delta=f"남은 목표: {remain_protein}g", delta_color="off")
m_top2.metric(label="오늘 누적 섭취 칼로리", value=f"{today_calories} kcal")

st.divider()

st.subheader("🩺 오늘의 컨디션 & 부작용 체크")
symptoms = st.multiselect(
    "해당하는 증상을 선택하세요",
    ["없음 (컨디션 양호)", "울렁거림/메스꺼움", "속쓰림/위산 역류", "변비/복부 팽만", "피로감/어지럼증", "식욕 폭발(가짜 배고픔)"],
    default=["없음 (컨디션 양호)"]
)

st.divider()

st.subheader("📸 식단 사진 한 컷 분석")
uploaded_file = st.file_uploader("음식 사진을 찍거나 갤러리에서 선택하세요", type=["jpg", "jpeg", "png"])

portion_multiplier = st.radio(
    "섭취량 보정",
    options=[0.5, 0.7, 1.0, 1.3],
    format_func=lambda x: f"절반 (0.5x)" if x == 0.5 else (f"적게 (0.7x)" if x == 0.7 else (f"1인분 (1.0x)" if x == 1.0 else "많이 (1.3x)")),
    index=2,
    horizontal=True
)

if uploaded_file is not None:
    image = Image.open(uploaded_file)
    st.image(image, caption="업로드된 식단", use_container_width=True)
    
    if st.button("🔍 AI 성분 분석 및 기록 저장", type="primary", use_container_width=True):
        with st.spinner("음식 성분과 현재 약물 주기를 교차 분석 중입니다..."):
            prompt = f"""
            당신은 GLP-1 비만치료제(마운자로) 투약자의 근손실과 위장관 부작용을 예방하는 전문 영양·웰니스 코치입니다.
            의학적 처방이나 용량 변경 지시는 절대 하지 마세요.
            
            [사용자 현재 상태]
            - 현재 체중: {current_weight}kg (일일 목표 단백질: {target_protein}g, 현재까지 섭취한 단백질: {today_protein}g)
            - 투약 용량: {dose_mg}mg (최근 투약 후 {days_elapsed}일 경과, 추정 체내 잔존량 {active_mg}mg)
            - 현재 주기 단계: {phase_title}
            - 오늘 호소하는 컨디션/부작용: {', '.join(symptoms)}
            - 실제 섭취 비율: 사진 기준 {portion_multiplier}배 섭취
            
            사진 속 음식을 한국 표준 1인분 기준으로 분석한 뒤, 위 '실제 섭취 비율({portion_multiplier})'을 곱한 최종 섭취 영양성분을 계산하고,
            현재 약물 주기와 부작용에 맞춘 실용적인 피드백과 가장 필요한 보충제/식단 카테고리를 제안하세요.
            """
            
            response = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=[image, prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=MealAnalysisResult,
                    temperature=0.3,
                ),
            )
            
            result = json.loads(response.text)
            
            # Google Sheets DB에 텍스트·수치 로그 저장 (원본 사진은 저장 안 함)
            if worksheet is not None:
                try:
                    worksheet.append_row([
                        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        user_id,
                        current_weight,
                        dose_mg,
                        days_elapsed,
                        active_mg,
                        ", ".join(symptoms),
                        ", ".join(result["foods_detected"]),
                        result["calories"],
                        result["protein_g"],
                        result["carbs_g"],
                        result["fat_g"],
                        result["gi_burden"],
                        result["curation_category"]
                    ])
                    st.toast("✅ 구글 시트 DB에 식단 기록이 저장되었습니다!")
                except Exception as e:
                    st.error(f"시트 저장 중 오류 발생: {e}")
            
            st.success("분석 및 기록 완료!")
            
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("칼로리", f"{result['calories']} kcal")
            m2.metric("단백질", f"{result['protein_g']} g")
            m3.metric("탄수화물", f"{result['carbs_g']} g")
            m4.metric("지방", f"{result['fat_g']} g")
            
            st.write(f"**🍽️ 인식된 메뉴:** {', '.join(result['foods_detected'])} (위장 부담도: **{result['gi_burden']}**)")
            st.warning(f"**💡 주기 맞춤 코칭:** {result['coaching_feedback']}")
            
            cat_key = result.get("curation_category", "WPI_PROTEIN")
            item = CURATION_CATALOG.get(cat_key, CURATION_CATALOG["WPI_PROTEIN"])
            
            with st.container(border=True):
                st.markdown(f"#### 🎯 지금 상태에 딱 맞는 추천 솔루션")
                st.markdown(f"**{item['title']}**")
                st.write(f"추천 이유: {result['curation_reason']}")
                st.caption(item['desc'])
                st.link_button("👉 최저가·성분 확인하기 (제휴 링크)", item['link'])
                st.caption("※ 이 추천은 제휴 마케팅 활동의 일환으로, 구매 시 일정액의 수수료를 제공받을 수 있습니다.")
