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

# 5. 통합 AI 응답 스키마 (식단 + 인바디 자동 판별)
class UnifiedAnalysisResult(BaseModel):
    image_type: str = Field(description="이미지 유형 판별: 음식/음료/영양제 사진이면 'MEAL', 인바디 앱 캡처나 체성분 결과지 사진이면 'INBODY' 반환")
    
    # 식단 분석용 필드 (INBODY일 경우 0 또는 빈 리스트 반환)
    foods_detected: list[str] = Field(description="MEAL인 경우 인식된 음식명과 추정 중량 리스트, INBODY면 빈 리스트 []")
    calories: int = Field(description="MEAL인 경우 총 추정 칼로리 (kcal), INBODY면 0")
    protein_g: float = Field(description="MEAL인 경우 추정 단백질 (g), INBODY면 0.0")
    carbs_g: float = Field(description="MEAL인 경우 추정 탄수화물 (g), INBODY면 0.0")
    fat_g: float = Field(description="MEAL인 경우 추정 지방 (g), INBODY면 0.0")
    gi_burden: str = Field(description="MEAL인 경우 위장 부담도: 낮음, 보통, 높음 중 택1, INBODY면 '낮음'")
    
    # 인바디 분석용 필드 (MEAL일 경우 0 반환)
    weight_kg: float = Field(description="INBODY인 경우 추출된 체중 (kg), MEAL이면 0.0")
    skeletal_muscle_kg: float = Field(description="INBODY인 경우 추출된 골격근량 (kg), MEAL이면 0.0")
    body_fat_kg: float = Field(description="INBODY인 경우 추출된 체지방량 (kg), MEAL이면 0.0")
    body_fat_pct: float = Field(description="INBODY인 경우 추출된 체지방률 (%), MEAL이면 0.0")
    bmr_kcal: int = Field(description="INBODY인 경우 추출된 기초대사량 (kcal, 없으면 0), MEAL이면 0")
    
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

# 구글 시트 연결 오류 안내 (연결 실패 시에도 아래 화면은 정상 작동)
if sheet_error:
    st.sidebar.warning(f"DB 미연동 모드: {sheet_error}")

# Google Sheets에서 최신 인바디 체중 및 이전 골격근량 조회
latest_weight = 82.0
prev_muscle = None
if inbody_ws is not None:
    try:
        ib_records = inbody_ws.get_all_records()
        user_ib = [r for r in ib_records if str(r.get("user_id")) == user_id and float(r.get("weight_kg", 0)) > 0]
        if user_ib:
            latest_weight = float(user_ib[-1]["weight_kg"])
            if float(user_ib[-1].get("skeletal_muscle_kg", 0)) > 0:
                prev_muscle = float(user_ib[-1]["skeletal_muscle_kg"])
    except Exception as e:
        st.warning(f"인바디 기록 조회 지연: {e}")

with st.expander("⚙️ 내 투약 및 목표 설정", expanded=False):
    col1, col2 = st.columns(2)
    with col1:
        current_weight = st.number_input("현재 체중 (kg) · 인바디 자동연동", min_value=40.0, max_value=200.0, value=latest_weight, step=0.1)
        dose_mg = st.selectbox("현재 투약 용량 (mg)", [2.5, 5.0, 7.5, 10.0, 12.5, 15.0], index=1)
    with col2:
        last_dose_date = st.date_input("최근 주사일", value=date.today())
        weeks_used = st.number_input("해당 용량 유지 주차", min_value=1, max_value=52, value=4)

target_protein = round(current_weight * 1.5)
days_elapsed = max(0, (date.today() - last_dose_date).days)
active_mg, phase_title, phase_guide = calculate_active_level(dose_mg, days_elapsed, weeks_used)

# 오늘 누적 섭취량 계산
today_str = datetime.now().strftime("%Y-%m-%d")
today_protein = 0.0
today_calories = 0
if meal_ws is not None:
    try:
        records = meal_ws.get_all_records()
        for r in records:
            if str(r.get("user_id")) == user_id and str(r.get("timestamp", "")).startswith(today_str):
                today_protein += float(r.get("protein_g", 0))
                today_calories += int(r.get("calories", 0))
    except Exception as e:
        st.warning(f"식단 기록 조회 지연: {e}")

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

st.subheader("📸 식단 또는 인바디 캡처 한 컷 올리기")
uploaded_file = st.file_uploader("음식 사진이나 인바디 앱 결과 캡처 화면을 선택하세요 (AI가 자동 구분)", type=["jpg", "jpeg", "png"])

portion_multiplier = st.radio(
    "섭취량 보정 (식단 사진일 때만 적용됩니다)",
    options=[0.5, 0.7, 1.0, 1.3],
    format_func=lambda x: f"절반 (0.5x)" if x == 0.5 else (f"적게 (0.7x)" if x == 0.7 else (f"1인분 (1.0x)" if x == 1.0 else "많이 (1.3x)")),
    index=2,
    horizontal=True
)

if uploaded_file is not None:
    image = Image.open(uploaded_file)
    st.image(image, caption="업로드된 이미지", use_container_width=True)
    
    if st.button("🔍 AI 자동 판별 · 분석 및 기록 저장", type="primary", use_container_width=True):
        with st.spinner("이미지 유형을 판별하고 맞춤 데이터를 분석 중입니다..."):
            prev_muscle_info = f"{prev_muscle}kg" if prev_muscle else "이전 기록 없음"
            prompt = f"""
            당신은 GLP-1 비만치료제(마운자로) 투약자의 근손실과 위장관 부작용을 예방하는 전문 영양·체성분 코치입니다.
            의학적 처방이나 용량 변경 지시는 절대 하지 마세요.

            먼저 업로드된 이미지가 [음식/음료/영양제 사진]인지 [인바디(InBody) 앱 결과 캡처 또는 체성분 결과지]인지 정확히 판별하여 `image_type`에 'MEAL' 또는 'INBODY'를 반환하세요.

            [사용자 현재 상태]
            - 현재 체중: {current_weight}kg (직전 측정 골격근량: {prev_muscle_info}, 일일 목표 단백질: {target_protein}g)
            - 투약 용량: {dose_mg}mg (최근 투약 후 {days_elapsed}일 경과, 추정 체내 잔존량 {active_mg}mg)
            - 현재 주기 단계: {phase_title}
            - 오늘 호소하는 컨디션/부작용: {', '.join(symptoms)}

            [분류별 분석 지침]
            1. image_type == 'MEAL' 인 경우:
               - 사진 속 음식을 한국 표준 1인분 기준으로 분석한 뒤, 실제 섭취 비율({portion_multiplier}배)을 곱한 최종 칼로리·단백질·탄수화물·지방을 계산하세요.
               - 현재 약물 주기와 부작용에 맞춘 식단 피드백과 보충제/식단 카테고리를 제안하세요.
            2. image_type == 'INBODY' 인 경우:
               - 화면에서 체중(kg), 골격근량(kg), 체지방량(kg), 체지방률(%), 기초대사량(kcal) 숫자를 정확히 추출하세요.
               - 직전 골격근량({prev_muscle_info}) 및 현재 체중 대비 골격근량 유지 수준을 평가하고, 근손실 방어를 위한 단백질 섭취 전략을 코칭하세요.
            """
            
            try:
                response = client.models.generate_content(
                    model="gemini-2.5-flash",
                    contents=[image, prompt],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=UnifiedAnalysisResult,
                        temperature=0.2,
                    ),
                )
            except Exception as api_err:
                st.error(f"Gemini API 호출 오류 상세: {api_err}")
                st.stop()
            
            result = json.loads(response.text)
            img_type = result.get("image_type", "MEAL").upper()
            
            # 분기 1: 인바디 캡처인 경우
            if img_type == "INBODY":
                if inbody_ws is not None:
                    try:
                        inbody_ws.append_row([
                            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            user_id,
                            result["weight_kg"],
                            result["skeletal_muscle_kg"],
                            result["body_fat_kg"],
                            result["body_fat_pct"],
                            result["bmr_kcal"],
                            result["coaching_feedback"]
                        ])
                        st.toast("✅ 인바디 체성분 데이터가 구글 시트에 저장되었습니다!")
                    except Exception as e:
                        st.error(f"시트 저장 중 오류 발생: {e}")
                
                st.success("📊 인바디(InBody) 결과 분석 및 체중 자동 업데이트 완료!")
                
                i1, i2, i3, i4 = st.columns(4)
                i1.metric("체중", f"{result['weight_kg']} kg")
                muscle_delta = f"{round(result['skeletal_muscle_kg'] - prev_muscle, 1)} kg" if (prev_muscle and result['skeletal_muscle_kg'] > 0) else None
                i2.metric("골격근량", f"{result['skeletal_muscle_kg']} kg", delta=muscle_delta)
                i3.metric("체지방량", f"{result['body_fat_kg']} kg")
                i4.metric("체지방률", f"{result['body_fat_pct']} %")
                
                st.warning(f"**💪 체성분 & 근손실 방어 코칭:** {result['coaching_feedback']}")

            # 분기 2: 음식 사진인 경우
            else:
                if meal_ws is not None:
                    try:
                        meal_ws.append_row([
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
                        st.toast("✅ 식단 분석 결과가 구글 시트에 저장되었습니다!")
                    except Exception as e:
                        st.error(f"시트 저장 중 오류 발생: {e}")
                
                st.success("🍽️ 식단 성분 분석 및 기록 완료!")
                
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("칼로리", f"{result['calories']} kcal")
                m2.metric("단백질", f"{result['protein_g']} g")
                m3.metric("탄수화물", f"{result['carbs_g']} g")
                m4.metric("지방", f"{result['fat_g']} g")
                
                st.write(f"**🍽️ 인식된 메뉴:** {', '.join(result['foods_detected'])} (위장 부담도: **{result['gi_burden']}**)")
                st.warning(f"**💡 주기 맞춤 코칭:** {result['coaching_feedback']}")
            
            # 공통: 맞춤 솔루션 큐레이션 카드 출력
            cat_key = result.get("curation_category", "WPI_PROTEIN")
            item = CURATION_CATALOG.get(cat_key, CURATION_CATALOG["WPI_PROTEIN"])
            
            with st.container(border=True):
                st.markdown("#### 🎯 지금 상태에 딱 맞는 추천 솔루션")
                st.markdown(f"**{item['title']}**")
                st.write(f"추천 이유: {result['curation_reason']}")
                st.caption(item['desc'])
                st.link_button("👉 최저가·성분 확인하기 (제휴 링크)", item['link'])
                st.caption("※ 이 추천은 제휴 마케팅 활동의 일환으로, 구매 시 일정액의 수수료를 제공받을 수 있습니다.")
